from datetime import datetime, timezone
from types import SimpleNamespace
import unittest

from app.modules.search.source_index import SearchSourceIndexResolver
from app.providers.microsoft.onedrive_mapper import make_item_id


class SearchSourceIndexResolverTest(unittest.TestCase):
    def _resolver(self, parent_map):
        resolver = SearchSourceIndexResolver(session=None)
        resolver._parent_maps[("tenant-a", "source-a")] = parent_map
        return resolver

    def _source(self, external_id, metadata=None, *, tenant_id="tenant-a", source_id="source-a"):
        return SimpleNamespace(
            tenant_id=tenant_id,
            external_source_id=source_id,
            external_asset_id=external_id,
            source_metadata=metadata or {},
            filename="asset.jpg",
            mime_type="image/jpeg",
            size_bytes=2048,
            source_created_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
            source_modified_at=datetime(2026, 8, 2, tzinfo=timezone.utc),
        )

    def test_point_lookup_preserves_breadth_first_order_and_missing_parents(self):
        from unittest.mock import Mock

        metadata = {
            "file-a": {"parents": ["folder-a", "folder-b"]},
            "folder-a": {"parents": ["root", "missing"]},
            "folder-b": {"parents": ["root", "file-a"]},
            "root": {},
        }
        session = Mock()
        looked_up = []

        def execute(statement):
            from sqlalchemy.dialects import postgresql
            query = statement.compile(dialect=postgresql.dialect())
            params = query.params
            self.assertEqual(params["tenant_id_1"], "tenant-a")
            self.assertEqual(params["external_source_id_1"], "source-a")
            self.assertIn("source_assets.deleted_at IS NULL", str(query))
            external_id = params["external_asset_id_1"]
            if isinstance(external_id, (list, tuple)):
                return SimpleNamespace(all=lambda: [(key, metadata[key]) for key in external_id if key in metadata])
            looked_up.append(external_id)
            return SimpleNamespace(one_or_none=lambda: (metadata[external_id],) if external_id in metadata else None)

        session.execute.side_effect = execute
        resolver = SearchSourceIndexResolver(session, point_lookup=True)
        source = self._source("file-a", metadata["file-a"])
        expected = self._resolver({
            k: resolver._parent_ids(v) for k, v in metadata.items()
        }).for_source(source)
        self.assertEqual(resolver.for_source(source), expected)
        self.assertEqual(expected.ancestor_ids, ("file-a", "folder-a", "folder-b", "root", "missing"))
        self.assertEqual(looked_up, list(expected.ancestor_ids))
        self.assertEqual(resolver._parent_maps, {})

    def test_point_lookup_preserves_legacy_parent_normalization_and_128_limit(self):
        from unittest.mock import Mock
        session = Mock()
        def metadata_for(external_id):
            if external_id == "file":
                return {"drive_id": "drive", "parent_item_id": "folder"}
            if external_id == make_item_id("drive", "folder"):
                return {"parents": ["node0"]}
            return {"parents": [f"node{int(external_id[4:])+1}"]}

        def execute(statement):
            external_id = statement.compile().params["external_asset_id_1"]
            if isinstance(external_id, (list, tuple)):
                return SimpleNamespace(all=lambda: [(key, metadata_for(key)) for key in external_id])
            return SimpleNamespace(one_or_none=lambda: (metadata_for(external_id),))
        session.execute.side_effect = execute
        resolver = SearchSourceIndexResolver(session, point_lookup=True)
        actual = resolver.for_source(self._source("file", {"drive_id": "drive", "parent_item_id": "folder"}))
        self.assertEqual(actual.ancestor_ids[:3], ("file", make_item_id("drive", "folder"), "node0"))
        self.assertEqual(len(actual.ancestor_ids), 128)
        self.assertEqual(session.execute.call_count, 128)

    def test_point_lookup_falls_back_on_concurrent_parent_change(self):
        from unittest.mock import Mock
        session = Mock()
        session.execute.side_effect = [
            SimpleNamespace(one_or_none=lambda: ({"parents": ["old-root"]},)),
            SimpleNamespace(one_or_none=lambda: ({},)),
            SimpleNamespace(all=lambda: [("file", {"parents": ["new-root"]}), ("old-root", {})]),
            SimpleNamespace(all=lambda: [("file", {"parents": ["new-root"]}), ("new-root", {})]),
        ]
        resolver = SearchSourceIndexResolver(session, point_lookup=True)
        actual = resolver.for_source(self._source("file", {"parents": ["old-root"]}))
        self.assertEqual(actual.ancestor_ids, ("file", "new-root"))
        self.assertEqual(session.execute.call_count, 4)

    def test_ancestor_ids_include_self_and_every_parent(self):
        resolver = self._resolver({"file-a": ("folder-a",), "folder-a": ("root-a",), "root-a": ()})
        details = resolver.for_source(self._source("file-a", {"parents": ["folder-a"]}))
        self.assertEqual(details.source_id, "source-a")
        self.assertEqual(details.parent_id, "folder-a")
        self.assertEqual(details.ancestor_ids, ("file-a", "folder-a", "root-a"))

    def test_reindex_after_a_move_uses_the_current_parent_chain(self):
        resolver = self._resolver({"file-a": ("new-root",), "new-root": (), "old-root": ()})
        details = resolver.for_source(self._source("file-a", {"parents": ["new-root"]}))
        self.assertEqual(details.ancestor_ids, ("file-a", "new-root"))
        self.assertNotIn("old-root", details.ancestor_ids)

    def test_parent_chains_are_isolated_by_external_source(self):
        resolver = SearchSourceIndexResolver(session=None)
        resolver._parent_maps[("tenant-a", "source-a")] = {
            "file-a": ("root-a",), "root-a": (),
        }
        resolver._parent_maps[("tenant-a", "source-b")] = {
            "file-a": ("root-b",), "root-b": (),
        }
        source_b = SimpleNamespace(
            tenant_id="tenant-a", external_source_id="source-b",
            external_asset_id="file-a", source_metadata={}, filename="asset.jpg",
        )
        self.assertEqual(resolver.for_source(source_b).ancestor_ids, ("file-a", "root-b"))
    def test_typed_source_fields_are_normalized_at_index_time(self):
        details = self._resolver({"file-a": ()}).for_source(
            self._source(
                "file-a",
                {"width": "1200", "height": 800, "duration_ms": -1},
            ),
            source_type="google_drive",
        )
        self.assertEqual(details.source_provider, "google-drive")
        self.assertEqual(details.media_kind, "image")
        self.assertEqual(details.mime_type, "image/jpeg")
        self.assertEqual(details.extension, "jpg")
        self.assertEqual(details.width, 1200)
        self.assertEqual(details.height, 800)
        self.assertIsNone(details.duration_ms)
        self.assertEqual(details.file_size_bytes, 2048)
        self.assertEqual(details.source_created_at, "2026-08-01T00:00:00+00:00")

    def test_onedrive_is_a_searchable_source_provider(self):
        details = self._resolver({"file-a": ()}).for_source(
            self._source("file-a"), source_type="onedrive"
        )
        self.assertEqual(details.source_provider, "onedrive")

    def test_legacy_onedrive_parent_metadata_is_normalized_to_external_item_id(self):
        drive_id = "drive-a"
        parent_id = make_item_id(drive_id, "folder-a")
        file_id = make_item_id(drive_id, "file-a")
        resolver = self._resolver({
            file_id: (parent_id,),
            parent_id: (),
        })
        details = resolver.for_source(
            self._source(
                file_id,
                {
                    "drive_id": drive_id,
                    "parent_drive_id": drive_id,
                    "parent_item_id": "folder-a",
                },
            ),
            source_type="onedrive",
        )
        self.assertEqual(details.parent_id, parent_id)
        self.assertEqual(details.ancestor_ids, (file_id, parent_id))

    def test_cycles_are_bounded_and_cannot_escape_source(self):
        resolver = self._resolver({"file-a": ("folder-a",), "folder-a": ("file-a",)})
        self.assertEqual(resolver.for_source(self._source("file-a")).ancestor_ids, ("file-a", "folder-a"))

    def test_missing_parent_is_retained_without_an_unbounded_lookup(self):
        resolver = self._resolver({"file-a": ("missing-parent",)})
        details = resolver.for_source(self._source("file-a"))
        self.assertEqual(details.ancestor_ids, ("file-a", "missing-parent"))

    def test_parent_maps_are_isolated_by_tenant_and_external_source(self):
        resolver = SearchSourceIndexResolver(session=None)
        resolver._parent_maps[("tenant-a", "source-a")] = {"file-a": ("tenant-a-root",)}
        resolver._parent_maps[("tenant-b", "source-a")] = {"file-a": ("tenant-b-root",)}
        details = resolver.for_source(
            self._source("file-a", tenant_id="tenant-b", source_id="source-a")
        )
        self.assertEqual(details.ancestor_ids, ("file-a", "tenant-b-root"))


if __name__ == "__main__":
    unittest.main()
