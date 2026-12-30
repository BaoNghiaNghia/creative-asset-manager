"""Bind every worn-photo lease to its actual approved Main and the shop palette."""
from . import picked_colors as pc

VERSION = 1
# Supplier fronts intersected with C1717-No Custom v3. The live target is
# checked independently before preparing either batch. No approximate aliases.
AVAILABLE = ("Pepper", "Ivory", "Blue Jean", "Bay", "Moss", "Sandstone", "Grey")
C1717_AVAILABLE = (
    *AVAILABLE,
    "Black", "White", "Sage", "Denim", "Navy", "True Navy",
    "Blue Spruce", "Light Green", "Espresso", "Ice Blue", "Berry",
    "Red", "Seafoam", "Butter", "Chambray", "Khaki", "Granite",
    "Violet", "Blossom", "Chalky Mint", "Crimson", "Orchid",
    "Watermelon", "Terracotta", "Mustard", "Flo Blue",
)
AVAILABLE_BY_GARMENT = {
    "C1717": C1717_AVAILABLE,
    "G500": (
        "Black", "White", "Navy", "Sport Gray", "Sand",
        "Light Blue", "Light Pink", "Royal", "Ash", "Indigo Blue",
        "Irish Green", "Heliconia", "Military Green", "Maroon", "Heather red",
        "Dark Chocolate", "Red", "Forest Green", "Graphite Heather", "Purple",
    ),
    "G180": (
        "Black", "White", "Navy", "Sport Gray", "Dark Heather", "Sand",
        "Light Pink", "Ash", "Forest Green", "Maroon", "Royal", "Light Blue",
        "Heather Dark Green", "Heather Scarlet Red", "Dark Chocolate",
        "Military Green", "Red", "Heather Dark Navy",
    ),
    "G185": (
        "Black", "White", "Navy", "Sand", "Light Pink",
        "Forest Green", "Maroon", "Royal", "Heliconia", "Irish Green",
        "Light Blue", "Dark Chocolate", "Purple", "Cardinal Red", "Sapphire",
    ),
}
LEGACY_SHADES_BY_GARMENT = {
    "C1717": (*C1717_AVAILABLE, "Sapphire"),
    "G500": (*AVAILABLE_BY_GARMENT["G500"], "Dark Heather", "Charcoal", "Orange", "Sapphire"),
    "G180": (*AVAILABLE_BY_GARMENT["G180"], "Indigo Blue", "Carolina Blue", "Heliconia", "Orange", "Irish Green"),
    "G185": (*AVAILABLE_BY_GARMENT["G185"], "Sport Gray", "Dark Heather", "Ash", "Indigo Blue", "Carolina Blue", "Orange"),
}
WEAR = frozenset(range(4, 11))


def choices_for(garment_code: str = "C1717") -> tuple[str, ...]:
    sku = str(garment_code or "C1717").strip().upper()
    if sku not in AVAILABLE_BY_GARMENT:
        raise ValueError("unsupported_garment_palette")
    return AVAILABLE_BY_GARMENT[sku]


def valid(shades, garment_code: str = "C1717", *, allow_legacy: bool = True):
    sku = str(garment_code or "C1717").strip().upper()
    table = LEGACY_SHADES_BY_GARMENT if allow_legacy else AVAILABLE_BY_GARMENT
    allowed = table.get(sku)
    if not allowed:
        return False
    if not (
        isinstance(shades, list)
        and len(shades) == 7
        and all(isinstance(name, str) for name in shades)
        and len(set(shades)) == 7
    ):
        return False
    return set(shades).issubset(set(allowed))


def palette(d):
    return d.get(pc.KEY, {}).get("shades") or d.get("anchor_shades")


def grant(d):
    sku = d.get("garment_code") or "C1717"
    names = palette(d)
    if names is not None and not valid(names, sku):
        raise ValueError("template_palette_changed")
    choices = list(choices_for(sku))
    if names is not None:
        for name in names:
            if name not in choices:
                choices.append(name)
    from .picked_stock import FITTED_RENDERERS
    stock = d.get("stock_main", {})
    result = dict(choices=choices, shades=names, stock=stock.get("shade"))
    if stock.get("renderer") in FITTED_RENDERERS:
        result["stock_renderer"] = stock["renderer"]
    cov_bp = stock.get("coverage_bp")
    if type(cov_bp) is int and 7000 <= cov_bp <= 10000:
        result["stock_coverage_bp"] = cov_bp
    return result


def bind(d):
    n = d["slot"]
    if n in WEAR or n == 2:
        main = d.get("qa", {}).get("1")
        if not main or d.get("visual_passes", {}).get("1") != main:
            raise ValueError("missing_main")
        d["main_inputs"] = {**d.get("main_inputs", {}), str(n): main}
    if n == 3:
        d["panel_inputs"] = {str(i): d["qa"][str(i)] for i in (4,5,6,7)}


def ready(d):
    main = d.get("qa", {}).get("1")
    return bool(main and d.get("visual_passes", {}).get("1") == main
                and all(d.get("main_inputs", {}).get(str(n)) == main for n in WEAR)
                and all(d.get("panel_inputs", {}).get(str(n)) == d.get("qa", {}).get(str(n))
                        and d.get("qa", {}).get(str(n)) for n in (4,5,6,7)))


def changes(images, names, *, replace_primary=False, garment_code: str = "C1717"):
    """Rebuild stale dependents and unsupported shades, leave unrelated shots alone."""
    allowed = choices_for(garment_code)
    slots = {i.slot:i for i in images}
    if 1 not in slots or not isinstance(names, list) or len(names)!=7 or len(set(names))!=7:
        raise ValueError("missing_main_or_palette")
    target = list(names)
    redo = set()
    for index, name in enumerate(names):
        if name not in allowed:
            if index == 0 and not replace_primary:
                raise ValueError("main_color_review")
            target[index] = next(n for n in allowed if n not in target)
            redo.add(1 if not index else index+4)
    if 1 in redo:
        redo.update(slots)
    else:
        redo.update(n for n, image in slots.items() if n in WEAR and image.created_at < slots[1].created_at)
    if (3 in slots and target != names) or redo or (3 in slots and any(slots[n].created_at > slots[3].created_at for n in (4,5,6,7) if n in slots)):
        redo.add(3)
    if not valid(target, garment_code, allow_legacy=False):
        raise ValueError("no_palette")
    return target, sorted(redo.intersection(slots))
