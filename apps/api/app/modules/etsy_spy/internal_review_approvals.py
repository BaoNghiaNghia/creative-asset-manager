"""Operator-approved historical PNGs for private viewing while SMS render is held.

The 2026-12-14 approval covers 24 existing previews. Commitments carry no raw
listing, device or file identifiers. Revoking a commitment also prevents reading
that original while held. Never use this list for rendering or publication.
"""
import hashlib
import json


APPROVED = frozenset({
    "033b3441c519adcbec1e1c355b29f3ef4bdd940d7735d4738ecc657dace8121f",
    "04b657b3583dfcc42b8e0c08dba34a5897be39338010460c6519d6ef0b7c4e29",
    "04cb7bd78f983700ab5382d3ceab85911160eb14943936729fb787980e403443",
    "0881bf555b90f2484655a7ea3af101a3e80423c7900848a83b45f656ce38f238",
    "13d4691040b5f409be3adade4ad2d2051fe19a225693be392b6956751ffeb7b7",
    "23dced2450395bfed49300705febc523fad4caa9e24fb2bfbc5a7e5e9669ecb3",
    "2c687e8d1e098530136cab0f60539cd4f83c5912328f2bda10961f5315d4568e",
    "3484ec972ee2ad6377e2fe50c48ecf968c28e960ffc3224439ffa058fb15229d",
    "38ef0ff22481aa08725994b24ff917edd5e80ae07aa3d1e994265fcc06862702",
    "4dadd895b971cf5f749b3e4f7f6c7f8f09820c101d13cb7b47b0156372bfe762",
    "52608bcdc670ff16ae698c27d7d3be600eaa773c12dfb8a2e8a0250a9cf3a972",
    "5a4eb4850ef5dd791a993b7368dfa5adca1be73eb1f8b212aaf39fb254ffcf55",
    "7d319ee7efc19ae100ad3166a67b1b80b467014a7985bdce3b6cc704205f0c1d",
    "8e1aadf786a0e91f485b356008d2531d0a7165b517fe0eedf9ee526b5620e539",
    "93a25cc71cd345a154028910b37aae1137f6d6aa2b217882b780db30e88b6be6",
    "a187c069c8319013eeb51af638d7887d6176da33d584e179d3bd01af3311acd2",
    "af56b0639a06ae56e5fd69d671708635a0f03f8a6ffd79502612b74e412d7715",
    "b39710b93dba25fb8a4385af68d7b24a8896e75e20f0c12d1fdd09048de4e88d",
    "b97e80e6edb9a1dd442362ffc76d4fbaa659d2ad2a9df56c955d90bbb9c73c18",
    "c0012d5b264e33565b66ede33c6f7214e5b2fefc470d17e92d7799d596f21691",
    "c3a5f01866515d4542a1e2783cbb8043d4d7daaf605613142fbca591a34e8598",
    "cacaac536fbf09377c9a036603a0660eff5d62150600268cf3ef17419e887e17",
    "cdceb85fbf3a0cefb0f4a7128c2c4eb94698d5a2fd2368fcf9158932d42c8b1a",
    "f62de2ad9c4a8588ad86c6f70bf82a57be8e5987cdd137a98da1e62b57fce3c2",
})


def fingerprint(tenant, owner, listing, item):
    fields = [
        "cam-internal-preview-v1", tenant, owner, listing, item["pack_id"], item["slot"],
        item["garment_code"], item["placement"], item["source_sha256"],
        item["design_sha256"], item["output_sha256"],
    ]
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def approved(tenant, owner, listing, item):
    return (item.get("kind") == "muse_preview" and item.get("print_ready") is False
            and item.get("review_only") is True and item.get("rights_status") == "unverified"
            and fingerprint(tenant, owner, listing, item) in APPROVED)
