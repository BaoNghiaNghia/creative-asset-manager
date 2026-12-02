"""CAM_MUSE_NATURAL_COMMERCE_V4, adapted from the verified 2026-12-02 ZIP.

Only controlled theme labels and actions enter prompts; titles are untrusted.
No changes to artwork, lease, output contract, hero IDs or storage authority.
The approved package is identified by its immutable SHA in shared_video_policy.
"""
from __future__ import annotations

import re
from copy import deepcopy

VERSION = "CAM_MUSE_NATURAL_COMMERCE_V4"
LENSES = {"9:16": 50, "16:9": 85}
HERO_TYPES = {"9:16": "CAM_MUSE_HERO_9_16_V4", "16:9": "CAM_MUSE_HERO_16_9_V4"}
MOTION_TYPES = {"9:16": "CAM_MUSE_MOTION_9_16_V4", "16:9": "CAM_MUSE_MOTION_16_9_V4"}
REPAIR_TYPE = "CAM_MUSE_NATURAL_MOTION_REPAIR_V4"

NEGATIVE = (
    "AI-looking face, plastic skin, beauty filter, excessive skin smoothing, robotic movement, "
    "stiff posture, mannequin behavior, fake smile, constant eye contact, exaggerated acting, "
    "unnatural blinking, repetitive gestures, influencer-style product presentation, fashion runway, "
    "pointing at the artwork, pulling the shirt, deformed hands, extra fingers, oversized head, "
    "compressed torso, body morphing, face enlargement, unnatural body proportions, pasted head, "
    "artwork flickering, typography mutation, print drifting, mirrored text, inaccurate garment color, "
    "changing collar, artificial fabric physics, floating artwork, artificial background, "
    "excessive cinematic lighting, oversaturated colors, camera shake, aggressive zoom, digital push-in, "
    "pan, reframing, focus pumping, newly invented objects, subtitles, watermarks, added text or branding."
)

# Controlled lookup, never raw marketplace text. All actions are possible
# without inventing props/people. A real existing prop is optional only.
THEMES = {
    "holiday": ("a relaxed festive everyday moment", "briefly notice a festive detail already present, show a subtle warm reaction and settle naturally"),
    "birthday": ("a casual celebration moment", "react warmly to the celebration already suggested by the environment"),
    "coffee": ("a relaxed cafe or morning moment", "take a quiet relaxed moment, briefly looking toward an existing window or cafe detail if present"),
    "books": ("a quiet reading-inspired everyday setting", "show a thoughtful relaxed expression and natural posture change"),
    "pets": ("a friendly everyday moment", "react gently to the surroundings; interact with an animal only if already present and without obscuring the print"),
    "outdoors": ("a relaxed outdoor moment", "naturally observe the surrounding environment with relaxed posture"),
    "sports": ("a relaxed sports-day moment", "relax the shoulders and breathe naturally during a quiet moment"),
    "retro": ("a relaxed retro-inspired lifestyle moment", "make a comfortable weight shift and briefly look into the distance"),
    "humor": ("a lighthearted everyday moment", "show a spontaneous amused expression without exaggerated laughing"),
    "romance": ("a warm affectionate everyday moment", "use a subtle warm smile and relaxed gaze"),
    "gaming": ("a relaxed gaming-themed lifestyle moment", "enjoy a natural short break from the activity already suggested by the setting"),
    "music": ("a relaxed music-inspired everyday setting", "allow a very subtle natural head or shoulder movement"),
    "family": ("a warm everyday moment", "capture a warm and comfortable everyday expression"),
    "ride": ("a relaxed everyday moment before or after a ride", "settle into a relaxed stance"),
    "everyday": ("a relaxed everyday moment", "breathe naturally, gently change gaze and comfortably shift posture"),
}

NO_EXHALE = (
    "The person's mouth stays closed in a gentle closed-lip smile throughout; "
    "no exhaling, no breath vapor, no smoke, no steam, and never a pursed-lip "
    "exhale pose, even without visible vapor."
)
FRAMING_LOCK = (
    "Animate only the person in the supplied approved hero. Keep the exact hero "
    "composition as the fixed first and last frame framing reference. Keep full head, "
    "shoulders, artwork, entire shirt hem and meaningful visible trousers in frame. "
    "No zoom, push-in, pan, orbit, reframing, scale drift, body compression, face "
    "enlargement, morphing or newly invented scene details."
)
INK = (
    "The person wears the approved Comfort Colors C1717 short-sleeve crew-neck "
    "T-shirt in the CAM-authorized colorway (preserve the approved reference color; "
    "otherwise choose only as allowed by the existing garment/contrast contract), "
    "relaxed fit, flat sleeves, heavyweight cotton with structured drape, classic rib collar, "
    "seamless body, with the exact approved Native Master artwork printed front-center. "
    "Preserve exact typography, spelling, colors, layout, distress, shapes, artwork "
    "details and aspect ratio. The artwork must look printed into the cotton with faint "
    "fabric weave and realistic soft integration, retaining original ink colors and distress "
    "rather than inventing distress or muting the original. No sticker or pasted look; "
    "no sliding, flickering, mirroring, melting, redrawing or typography mutation."
)
PLACEMENT = (
    "Print placement (visual estimate only; never claim calibrated millimeter measurement): "
    "nominal collar-to-top-of-ink about 150 mm; minimum hem clearance about 50 mm. "
    "Approved print geometry takes precedence over advisory percentages. For a newly "
    "required hero without an approved print box, target compact ink width around "
    "35–40% of shirt body width at chest level excluding sleeves, maximum ink height "
    "around 40% of collar-to-hem length. If an otherwise suitable reference has oversized "
    "artwork, reduce only the ink box once as necessary; never repeatedly shrink; "
    "never enlarge an intentionally smaller approved print. Never modify the Native Master."
)
CASTING = (
    "One adult: age, appearance, hairstyle, body type and personal style chosen to fit "
    "the intended audience of this artwork; audience-aware casting, never a fixed age, "
    "face shape, hair template or recurring identity. Natural skin texture with subtle "
    "imperfections, believable adult anatomy, relaxed shoulders, natural body asymmetry, "
    "relaxed posture and an unforced expression. The subject may look slightly away from camera."
)
SOURCE_CHECK = (
    "Check the hero once before rendering: plausible head-to-body proportions, neck, "
    "shoulders, torso and limbs; full head, print, shirt hem and trousers; coherent perspective "
    "and lighting; exact current Native Master identity; approved print dimensions and safe crop "
    "clearance. Reuse an approved suitable SHA-bound hero. If an otherwise suitable hero needs "
    "print-size correction, edit only the ink box. If fundamentally distorted, prepare a coherent "
    "new photograph only under existing CAM authorization, never paste or resize a head. "
    "Do not animate an unsuitable source or repeat an integrity-refused edit."
)

def theme_for(story, title):
    theme = story.get("storyTheme", "everyday")
    # Keep all old theme assignments unchanged for pinned legacy contracts.
    # Books/music extend the new profile without changing story IDs or seeds.
    words = set(re.findall(r"[a-z0-9]+", str(title).lower()[:700]))
    if theme == "everyday":
        if words & {"book", "books", "reading", "reader", "bookish", "library", "bookworm"}:
            return "books"
        if words & {"music", "musician", "guitar", "piano", "concert", "violin", "drummer", "band"}:
            return "music"
    return theme if theme in THEMES else "everyday"

def _negative():
    # A universal renderer negative field is not negotiated. Include bounded
    # prohibitions in the actual prompt so existing workers consume them.
    return " Avoid: " + NEGATIVE

def _hero(ratio, setting, settings):
    lens = settings["heroLens9x16Mm" if ratio == "9:16" else "heroLens16x9Mm"]
    opening = (
        "Create an ultra-photorealistic vertical 9:16 candid lifestyle photograph for "
        "authentic T-shirt commerce video" if ratio == "9:16" else
        "Create a photorealistic 16:9 environmental lifestyle photograph suitable for "
        "authentic T-shirt commerce video")
    return " ".join((opening + ", as if captured by a friend using a high-quality smartphone "
        "or camera in a genuine everyday moment. The T-shirt is the primary product, but "
        "the person must look like a real customer naturally wearing it, not a model posing "
        "for an advertisement.", CASTING, INK, PLACEMENT,
        "Frame the complete head through mid-thighs or knees. Include crown, hair, "
        "shoulders, entire artwork, full shirt hem and meaningful visible jeans, khakis or trousers. "
        "Leave roughly 8–12% headroom and 6–10% lower-frame clearance as visual guidance, not gates. "
        f"Use {lens} mm equivalent perspective with sufficient eye-to-chest-level camera distance. "
        "Step the camera back rather than using a distorting wide-angle lens. Never enlarge "
        "the head or compress the torso. Establish the lifestyle story without making the shirt too small.",
        f"Setting: {setting}; appropriate to season, occasion and intended audience, "
        "with believable everyday environmental depth, neutral color, soft real-world "
        "daylight or window light and coherent contact shadows. Festive decorations only "
        "when relevant. Keep hands, arms, hair and objects clear of the print.",
        ("Preserve lighting appropriate to the existing reference scene."
         if settings["lightingStyle"] == "existing_reference" else "Prefer soft natural light."),
        SOURCE_CHECK, _negative()))

def _motion(ratio, action, settings):
    opening = ("Animate the supplied approved hero into ultra-photorealistic vertical "
               "9:16 lifestyle UGC footage" if ratio == "9:16" else
               "Animate the supplied approved hero into authentic photorealistic 16:9 "
               "environmental lifestyle footage")
    movement = ("A very small lateral step is allowed only with sufficient frame clearance "
                "and if the approved story supports it; never step toward camera."
                if ratio == "9:16" and settings["motionStyle"] != "subtle_posture" else
                "Favor small natural in-place posture changes and restrained torso movement. "
                "No forward steps, large turns or movement toward the camera.")
    expression = {"natural": "Natural unforced expression and gaze.",
                  "warm": "Prefer a relaxed warm expression.",
                  "calm": "Prefer a calm relaxed expression and gaze."}[settings["expressionStyle"]]
    framing = ("Keep face and full print naturally visible together where feasible."
               if settings["facePresentation"] == "face_and_print_visible"
               else "Keep the face naturally visible; no timed face quota.")
    return " ".join((opening + ", as if a genuine everyday moment recorded by a friend, "
        "not a staged commercial. One continuous native take, about 6 seconds.",
        "One coherent everyday action: " + action + ". Ground it in the actual approved "
        "hero environment. Never invent a person, animal, object, event or environmental detail "
        "to execute the action. If unsupported by the scene, use natural posture and gaze change instead.",
        "Begin naturally from the approved hero posture. Allow subtle breathing, realistic "
        "blinking, gentle eye movement, relaxed shoulders, natural weight transfer and small "
        "spontaneous expressions. Do not force eye contact, smiles, pointing, touching the "
        "shirt, dancing or promotional gestures.", expression, framing, movement, NO_EXHALE,
        "Maintain identical person, facial identity, hair, body proportions, garment fit, "
        "garment color, trousers and artwork. Realistic cotton movement responds to breathing "
        "and body motion. Preserve exact Native Master typography, spelling, colors, layout, "
        "distress and details with no flickering, drifting or distortion. No new text.",
        "Preserve approved camera distance, perspective, focal length, background, existing "
        "objects and lighting. End with a relaxed living posture, not a frozen frame or staged pose.",
        FRAMING_LOCK, _negative()))

# The repair template is an instruction to an authorized runner, not a second
# render request. Real QA details must be supplied at the time of repair.
REPAIR_BRANCHES = {
    "framing_or_anatomy_drift": "Lock framing, use minimal in-place movement, no turn, lean or step; prevent face enlargement and body compression.",
    "artwork_drift": "Reduce torso rotation; preserve approved print dimensions, placement and exact artwork. No hand or prop covering print.",
    "unnatural_expression": "Remove forced smiles; relaxed gaze, neutral natural expression, mouth closed, no exhale pose.",
    "other_material_defect": "Correct only the actual documented material defect, reduce movement as needed.",
}

def repair_template(ratio, action):
    return {
        "promptType": REPAIR_TYPE,
        "aspectRatio": ratio,
        "requiredSlots": ["failureCategory", "reportedDefect"],
        "allowedFailureCategories": list(REPAIR_BRANCHES),
        "failureBranches": dict(REPAIR_BRANCHES),
        "neverRepair": ["unsuitable_hero", "provider_policy_refusal", "integrity_check_failed", "renderer_integrity_unclassified"],
        "maxCorrectionTakes": 1,
        "authorizedRepairOnly": True,
        "template": " ".join((
            "Repair take for an authorized video job. Regenerate only the failed take using "
            "the same approved hero. Do not prepare a new hero or change the person, garment, "
            "artwork, setting or camera.",
            "Failure category: [FAILURE CATEGORY]. Reported defect: [REPORTED DEFECT].",
            "Correct only the documented defect; reduce motion amplitude according to the actual "
            "failure. Preserve gentle breathing, natural blinking, subtle gaze and comfortable "
            "weight transfer. Do not automatically convert every repair into a motionless mannequin.",
            "Original action (keep its intent, reduce amplitude): " + action + ".", NO_EXHALE,
            "Preserve exact Native Master typography, spelling, colors, layout, distress and "
            "details; no flickering, drift, distortion or new text. Preserve natural anatomy, "
            "garment fit, print dimensions, perspective, background and lighting.",
            FRAMING_LOCK, "One continuous native take, about 6 seconds.", _negative())),
        "instructions": "Fill both slots from the real QA report, apply its failure branch, and respect the existing repair authorization and claim budget. Never generate from an unsuitable hero or bypass integrity/provider failures."
    }

def apply(story, snapshot, ratios, *, title):
    settings = snapshot["settings"]
    if settings.get("creativeProfile") != VERSION:
        return story
    theme = theme_for(story, title)
    setting, action = THEMES[theme]
    for ratio in ratios:
        plan = story["aspectPlans"].get(ratio)
        if ratio not in LENSES or not isinstance(plan, dict) or "referenceImagePrompt" not in plan:
            continue
        if plan.get("managedCreativeProfile") == VERSION:
            continue
        plan["managedCreativeProfile"] = VERSION
        plan["managedHeroPromptType"] = HERO_TYPES[ratio]
        plan["managedMotionPromptType"] = MOTION_TYPES[ratio]
        plan["heroFocalLengthMm"] = LENSES[ratio]
        plan["audienceTheme"] = theme
        plan["meaningfulAction"] = action
        plan["storyTitle"] = setting
        plan["beats"] = ["Begin in the supplied posture.", action, "Settle naturally."]
        plan["cameraDirection"] = "fixed full-head-to-mid-thighs-or-knees framing matching the hero"
        plan["referenceImagePrompt"] = _hero(ratio, setting, settings)
        plan["prompt"] = _motion(ratio, action, settings)
        plan["repairPromptSpec"] = repair_template(ratio, action)
        plan.pop("castingProfile", None)
        # Keep older advisory QA/scale markers for worker compatibility,
        # but never present conflicting 50mm lens text in a V4 wide plan.
        if ratio == "16:9":
            for key in ("heroRealismPolicy", "safeFramingPolicy"):
                if isinstance(plan.get(key), dict):
                    policy = deepcopy(plan[key])
                    policy["heroInstructions"] = policy["heroInstructions"].replace(
                        "50 mm equivalent", "85 mm equivalent")
                    plan[key] = policy
    story["narrativePrompt"] = story["aspectPlans"]["9:16"]["prompt"]
    return story
