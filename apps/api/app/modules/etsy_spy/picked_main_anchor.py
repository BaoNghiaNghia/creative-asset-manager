"""Bind every worn-photo lease to its actual approved Main and the shop palette."""
from . import picked_colors as pc

VERSION = 1
# Supplier fronts intersected with C1717-No Custom v3. The live target is
# checked independently before preparing either batch. No approximate aliases.
AVAILABLE = ("Pepper", "Ivory", "Blue Jean", "Bay", "Moss", "Sandstone", "Grey")
WEAR = frozenset(range(4, 11))


def valid(shades):
    return (isinstance(shades, list) and len(shades) == len(AVAILABLE)
            and all(isinstance(name, str) for name in shades) and set(shades) == set(AVAILABLE))


def palette(d):
    return d.get(pc.KEY, {}).get("shades") or d.get("anchor_shades")


def grant(d):
    names = palette(d)
    if names is not None and not valid(names):
        raise ValueError("template_palette_changed")
    from .picked_stock import FIT_VERSION, TOP_FIT_VERSION, COLLAR_CLEAR_VERSION
    stock = d.get("stock_main", {})
    result = dict(choices=list(AVAILABLE), shades=names, stock=stock.get("shade"))
    if stock.get("renderer") in (FIT_VERSION, TOP_FIT_VERSION, COLLAR_CLEAR_VERSION):
        result["stock_renderer"] = stock["renderer"]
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


def changes(images, names, *, replace_primary=False):
    """Rebuild stale dependents and unsupported shades, leave unrelated shots alone."""
    slots = {i.slot:i for i in images}
    if 1 not in slots or not isinstance(names, list) or len(names)!=7 or len(set(names))!=7:
        raise ValueError("missing_main_or_palette")
    target = list(names)
    redo = set()
    for index, name in enumerate(names):
        if name not in AVAILABLE:
            if index == 0 and not replace_primary:
                raise ValueError("main_color_review")
            target[index] = next(n for n in AVAILABLE if n not in target)
            redo.add(1 if not index else index+4)
    if 1 in redo:
        redo.update(slots)
    else:
        redo.update(n for n, image in slots.items() if n in WEAR and image.created_at < slots[1].created_at)
    if (3 in slots and target != names) or redo or (3 in slots and any(slots[n].created_at > slots[3].created_at for n in (4,5,6,7) if n in slots)):
        redo.add(3)
    if not valid(target):
        raise ValueError("no_palette")
    return target, sorted(redo.intersection(slots))
