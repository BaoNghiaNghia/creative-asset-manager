"""Jenca shot direction. Only controlled actions enter the provider prompt."""
import hashlib
import re

from .adult_subject import RULE

# Keep the runner/MP4 protocol stable for previously accepted jobs.
VERSION = "CAM_JENCA_VERTICAL_15_V2"
MOTION = "CAM_JENCA_REALTIME_1"
ASPECT = "9:16"
SECONDS = 15
DURATION = f"{SECONDS}s"
RESOLUTION = "720p"
BOUNDS = (SECONDS - 0.25, SECONDS + 0.25)
CUTS = (6, 8)
QA_HEADER = "X-CAM-Jenca-Shot-QA"

# Each pair links an off-axis cue to a physical response after the detail shot.
# Hands stay outside the print. Nothing depends on an invented prop.
BEATS = {
    "memorial": (
        ("Lower your gaze to the tribute with a gentle breath", "raise your eyes and give a quiet nod of remembrance"),
        ("Turn toward the light with a thoughtful expression", "relax your shoulders and acknowledge the tribute with a small nod"),
    ),
    "books": (
        ("Trace a line with your eyes, then glance down at the print", "look up and beckon the viewer closer with one hand at your side"),
        ("Tilt your head as if a line caught your attention and lean in", "turn an open palm up beside the hip as if sharing a favorite line"),
    ),
    "faith": (
        ("Look into the light and open one palm beside your waist", "turn back to the viewer and offer a welcoming nod"),
        ("Bow your head briefly as your shoulders relax", "lift your eyes and open both hands low in a gesture of gratitude"),
        ("Acknowledge someone offscreen with a small wave beside your face", "look down at the design and meet the lens with a gentle nod"),
    ),
    "wildlife": (
        ("Follow a playful movement low to the side with your eyes", "lean sideways for a second look and laugh"),
        ("Peer to one side and lift your eyebrows in recognition", "shift your weight back and point low beside you toward the same spot"),
    ),
    "school": (
        ("Raise one hand beside your head as if answering a question", "lower it and give a delighted nod"),
        ("Turn to acknowledge a greeting", "return a short wave beside your shoulder and face the lens"),
    ),
    "birthday": (
        ("React to a surprise just off camera with raised brows", "give one little celebratory fist pump beside the shoulder"),
        ("Lean toward the camera with playful anticipation", "open your palms low in a delighted reveal"),
    ),
    "holiday": (
        ("Look toward a familiar festive sound and tilt your head", "wave once at the edge of frame"),
        ("Exchange a knowing glance with the viewer", "bounce once on the beat and grin"),
    ),
    "outdoors": (
        ("Turn your head to take in the view", "point off to the side along the route and nod"),
        ("Lift your gaze to take in the view", "beckon low at your side and lean forward to set off"),
    ),
    "coffee": (
        ("Breathe in a familiar aroma and lift your chin", "release your shoulders and turn toward the morning light"),
        ("Follow a scent to one side and smile", "savor it with a small satisfied head tilt and exhale"),
    ),
    "pets": (
        ("Glance down toward a familiar sound by your feet", "pat the outside of your thigh once in invitation"),
        ("Lean a little to one side to look down", "curl your fingers in a low beckoning gesture and smile"),
    ),
    "sports": (
        ("Track the last play offscreen with a small lean", "pump one fist at shoulder height in celebration"),
        ("Brace for the result with your eyes up", "release the tension with a small victory bounce"),
    ),
    "gaming": (
        ("Lean forward on the last turn of a tense round", "answer the win with a quick fist pump at your side"),
        ("Watch a close finish with raised eyebrows", "give a low thumbs-up and lean back"),
    ),
    "ride": (
        ("Check the route to one side and shift your stance", "signal forward with one low hand and nod"),
        ("Scan the horizon and straighten your shoulders", "look back and wave the viewer along"),
    ),
    "family": (
        ("Turn toward a familiar voice with a warm smile", "wave low and lean toward the greeting"),
        ("Catch the viewer's eye and tip your head", "open one arm at your side in welcome"),
    ),
    "romance": (
        ("Catch a loved one's eye and dip your chin", "blow a small kiss from beside your cheek"),
        ("Meet the lens with a shy head tilt", "give a playful wink and a little wave beside your face"),
    ),
    "retro": (
        ("Catch a familiar rhythm with a shoulder pulse", "do a small side-to-side groove"),
        ("Recognize an old favorite and turn toward the sound", "snap once at your side and nod in time"),
    ),
    "music": (
        ("Tap the beat against your thigh", "answer with two rhythmic head nods"),
        ("Catch the beat with a short shoulder bounce", "mark the downbeat with a low wrist flick"),
    ),
    "humor": (
        ("Give the viewer a deadpan double take", "break into a genuine laugh with a small shoulder shake"),
        ("Raise one eyebrow at the camera", "give a low palms-up shrug as the joke lands"),
    ),
    "everyday": (
        ("Turn to a greeting and settle facing the lens", "give a quick wave beside the shoulder and shift your weight"),
        ("Catch the camera's eye and glance at the design", "present the shirt with a low open palm beside the seam and smile"),
        ("Look from the motif back to the viewer", "straighten one sleeve edge with a small outward flick and nod"),
    ),
}

TOPICS = (
    ("memorial", "memorial remembrance tribute bereavement rip"),
    ("books", "book books bookish reader reading librarian"),
    ("faith", "faith christian jesus scripture bible church"),
    ("wildlife", "hippo hippos wildlife zoo safari"),
    ("school", "teacher classroom school graduation graduate"),
    ("music", "music guitar concert band musician"),
)
OCCASIONS = (
    ("valentine", "valentine valentines", "a warm Valentine's greeting"),
    ("birthday", "birthday", "a birthday celebration"),
    ("graduation", "graduation graduate", "a proud graduation moment"),
    ("wedding", "wedding anniversary", "a wedding or anniversary toast"),
    ("christmas", "christmas xmas", "a Christmas reunion"),
    ("halloween", "halloween", "a playful Halloween surprise"),
    ("easter", "easter", "a joyful Easter greeting"),
    ("mothers_day", "mothersday", "a Mother's Day thank-you"),
    ("fathers_day", "fathersday", "a Father's Day thank-you"),
)


def direction(theme, *, title="", keyword="", identity=""):
    # Bounded classification only. Never return listing strings to the renderer.
    words = set()
    for field in (title, keyword):
        if isinstance(field, str):
            label = re.sub(r"\b(mother|father)['’]?s?\s+day\b", r"\1sday", field[:700].lower())
            words.update(re.findall("[a-z0-9]+", label))
    topic = next((k for k, cues in TOPICS if words.intersection(cues.split())), None)
    topic = topic or (theme if theme in BEATS else "everyday")
    occasion, context = next(((k, phrase) for k, cues, phrase in OCCASIONS
                              if words.intersection(cues.split())), ("general", "an everyday encounter"))
    if topic == "memorial" or {"forever", "hearts"} <= words or {"in", "memory"} <= words:
        topic, occasion, context = "memorial", "remembrance", "a respectful moment of remembrance"
    seed = hashlib.sha256(f"{MOTION}|{identity}|{topic}|{occasion}".encode()).digest()
    index = seed[2] % len(BEATS[topic])
    return topic, occasion, index, context, ("left", "right")[seed[1] % 2]


def brief(theme, **labels):
    topic, occasion, index, context, side = direction(theme, **labels)
    opening, ending = BEATS[topic][index]
    start, end = CUTS
    script = (
        f"Live action, vertical {ASPECT}, {SECONDS} seconds. Three separate shots. Instant edits, no dissolves, fades or blended frames. "
        f"Play {context} in the existing setting. React to the actual print. "
        "Natural 1x speed throughout. No slow motion, speed ramps, freeze frames, stutter or loops. "
        f"0-{start}s FULL SHIRT, head through thighs. {opening}. Keep the torso facing us. "
        f"HARD CUT at {start}s. {start}-{end}s DESIGN CLOSE-UP. Start already close. "
        f"Slide the camera a few centimeters {side} at constant speed from first to last frame. "
        "Show the whole sharp print with fabric around all edges. Cotton moves naturally. "
        "No hands in this shot. No zoom, digital push-in, focus hunt or still insert. "
        f"HARD CUT at {end}s. {end}-{SECONDS}s RETURN to the full shirt. In one natural movement, {ending}. "
        "Keep the arms clear of the graphic. Same adult, anatomy, garment, light and background. "
        "Preserve every letter, illustration, color, scale and placement across cuts. "
        "No new props, people, captions, logos or overlays. " + RULE
    )
    return script, {"motion": MOTION, "topic": topic, "occasion": occasion,
                    "action": index, "slide": side, "promptSha": hashlib.sha256(script.encode()).hexdigest()}


def prompt(theme: str, **labels) -> str:
    return brief(theme, **labels)[0]


def policy():
    return {
        "version": VERSION, "aspectRatio": ASPECT, "resolution": RESOLUTION,
        "duration": DURATION, "targetDurationSeconds": SECONDS,
        "acceptedDurationSeconds": list(BOUNDS), "motion": MOTION,
        "minimumShots": 2, "mandatoryCut": True, "plannedCutsSeconds": list(CUTS),
        "requiredShots": ["full_shirt", "design_close_up_on_shirt"],
        "shotQaHeader": QA_HEADER,
        "instructions": (
            "Use the approved vertical hero. Watch the original at normal speed. "
            "Verify full shirt, a real cut to a legible complete print, smooth real-time "
            "motion through the detail, unchanged ink and continuity. Hold zoom-only, "
            "stuttering, frozen or uncertain results for review without another render. "
            "Report actual frame times and digest. Never infer QA from the prompt or metadata."
        ),
    }
