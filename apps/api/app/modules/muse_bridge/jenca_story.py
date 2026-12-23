"""Jenca shot direction. Only controlled actions enter the provider prompt."""
import hashlib
import re
from typing import NamedTuple

from .adult_subject import RULE

# Keep the runner/MP4 protocol stable for previously accepted jobs.
VERSION = "CAM_JENCA_VERTICAL_15_V2"
LEGACY_MOTION = "CAM_JENCA_HANDHELD_UGC_1"
MOTION = "CAM_JENCA_HANDHELD_UGC_2"
BODY_HEADER = "X-CAM-Jenca-Body-QA"
BODY = (
    "One adult alone throughout. Exactly two arms and two hands, each connected to its own shoulder "
    "and sleeve. Keep left and right distinct. No extra limbs, hands entering frame, contact, "
    "reflections or merged bodies. Plain ribbed front neckline against bare skin. "
    "Back-neck label stays hidden behind neck. Never show a front tag, label, tab or text at collar. "
)
ASPECT = "9:16"
SECONDS = 15
DURATION = f"{SECONDS}s"
RESOLUTION = "720p"
BOUNDS = (SECONDS - 0.25, SECONDS + 0.25)
QA_HEADER = "X-CAM-Jenca-Shot-QA"
REVIEW_HEADER = "X-CAM-Jenca-Story-QA"


class Scene(NamedTuple):
    frame: str
    event: str
    payoff: str
    audio: str
    cut: int


SCENES = {
    "books": Scene(
        'Leaving a bookshop, two plain novels tucked securely under the left arm at the hip. Right arm relaxed.',
        'Backpedal as the reader steps into the sun and glances from the books to the tee.',
        'The reader tilts the pair outward slightly with the left arm, grins and walks on. Pivot to follow.',
        'Door chime, pages rustling. Offscreen voice: "You said one book!" Reader: "One series."',
        5,
    ),
    "romance": Scene(
        'Alone on a sunlit stoop, looking down at ONE red rose held upright to the side. Right elbow slightly bent. Right fingers visibly curled around the green stem beside her right hip, red bloom ABOVE that fist outside her right elbow. Left arm relaxed at her left side. Both hands fully in frame.',
        'Move closer as she looks down at the petals and smiles. The rose stays in that hand beside her hip.',
        'She raises the same rose outside her right shoulder, smells it and smiles at the lens. Left hand stays down. Keep a little distance.',
        'Birds, quiet steps. She says softly: "You remembered?"',
        6,
    ),
    "faith": Scene(
        "At a cozy cafe, already leaning sideways to lift a canvas tote from a spare chair next to her. One spare coffee cup on the table near that chair. Friend behind the camera is approaching.",
        "Follow the tote down off the chair. She tucks it beside her feet and slides the chair toward the arriving friend. Step into the gap.",
        "Drop to seated eye level as she slides the spare cup across the table to us and takes the adjacent seat.",
        "Chair scrape, cafe hum, cup sliding. Only the wearer speaks as the chair opens: \"Saved you a seat.\"",
        5,
    ),
    "game": Scene(
        "At a kitchen table, leaning forward in the middle of a game, pencil already touching paper. One sheet with a small hand-drawn unfinished tic-tac-toe grid in the lower foreground, her whole shirt clear above it.",
        "Dip to the pencil as she draws an X. Follow her amused look down to the matching game on her shirt.",
        'She sets the pencil beside the paper, leaning back to wait for the next move.',
        "Pencil scratching, paper sliding. Friend behind phone: \"Is that your strategy?\" She replies: \"Your move.\"",
        4,
    ),
    "memorial": Scene(
        "Walking along a quiet zoo path beside a hippo viewing window, holding one small old photo of a hippo low by her side, halfway to a stop near the glass. Only the hippo is in the photo.",
        "Walk alongside as she slows beside the window and lifts the photo next to the printed tribute. Frame both briefly, then she lowers the photo.",
        'She rests the photo beside her hip, smiling softly at the glass. Follow alongside.',
        "Quiet steps, leaves and distant water only. No speech, sighs, sobbing or exaggerated grief.",
        6,
    ),
    "tribute": Scene(
        "On a quiet garden path, walking toward a bench with one small flower held low.",
        "Follow as the wearer reaches the bench and looks from the flower to the printed tribute.",
        "Lower the phone a little as they lay the flower on the bench and sit beside it.",
        "Footsteps, leaves, soft breeze only. No speech or sighs.",
        5,
    ),
    "wildlife": Scene(
        "Mid-step on a wildlife trail, holding binoculars low at the hip.",
        "Follow the wearer as they spot movement, stop at a rail and turn back to share the discovery.",
        'They rest the binoculars on the rail and glance toward the lens.',
        "Bird calls and footsteps. Wearer: \"Here, you look.\"",
        4,
    ),
    "school": Scene(
        "An adult teacher reaching for a stack of notebooks on a classroom desk, empty adult training room.",
        "Follow as one notebook slips and the teacher catches it against the desk.",
        "They fan the notebooks onto the front row and pull a chair out for us.",
        "Paper rustle and chair legs only.",
        5,
    ),
    "birthday": Scene(
        "At a birthday kitchen table, already sliding an open gift box aside, wearing the gift tee.",
        'Step back slightly as the wearer notices the ribbon matches their new tee.',
        'They set the ribbon down and beam at the lens.',
        "Box sliding, footsteps. Wearer: \"You remembered!\"",
        6,
    ),
    "holiday": Scene(
        "Kneeling by a pile of paper gift bags, lifting one with a bright ribbon.",
        "Track the bag as the wearer spots the unexpected one and steps toward us.",
        'They place the bag on the low bench and nod with a grin.',
        "Paper crinkle. Friend: \"For me?\" Wearer: \"Open it!\"",
        4,
    ),
    "outdoors": Scene(
        "Halfway up a wooded trail, stepping over a root near a clearing.",
        "Walk backwards as the hiker reaches level ground and turns to take in the view.",
        'The hiker smiles and turns slightly toward the clearing.',
        "Crunching steps and birds. Hiker: \"Worth it, right?\"",
        6,
    ),
    "coffee": Scene(
        "Reaching for two takeaway cups on a cafe counter, sleeves plain.",
        "Track sideways as the wearer collects both drinks and checks which one belongs to us.",
        'They set one cup on the counter and smile at us.',
        "Cafe hum, cup tap. Wearer: \"Oat milk, right?\"",
        4,
    ),
    "pets": Scene(
        "Reaching for a leash on a hook by the entrance, keys in the other hand at hip height.",
        "Follow the leash as a jingle makes the wearer turn and move quickly to the door.",
        "They swing the door wide for the unseen dog and hurry onto the porch. Follow.",
        "Leash clip, eager paws offscreen. Wearer: \"Walk?\"",
        5,
    ),
    "sports": Scene(
        "Jogging toward a ball at the sideline of a neighborhood field.",
        "Track the player trapping the ball with one foot and looking up at a friend.",
        "Follow as the player rolls the ball back toward the filmer and takes off for a return pass.",
        "Sneakers on turf. Wearer: \"Your turn!\"",
        4,
    ),
    "gaming": Scene(
        "At home on a couch, leaning forward over a controller held low, a second controller beside them.",
        "Pan as they finish a round and slide over to make space.",
        'They glance at the spare controller and start the rematch.',
        "Game sounds, button clicks. Friend: \"Rematch?\" Wearer: \"Best of three.\"",
        6,
    ),
    "ride": Scene(
        "Stepping alongside a parked bicycle, helmet at one hip.",
        "Follow as the rider unlocks the bike and wheels it off its stand.",
        "They wheel the bike out of the gate on foot. Walk alongside.",
        "Lock click, tire crunch. Rider: \"Ready?\"",
        5,
    ),
    "family": Scene(
        "Walking into a kitchen carrying a plate with two cookies low by the hip.",
        "Move aside as the wearer sets the plate down and splits the larger cookie.",
        'They set the bigger half on a napkin and grin.',
        "Plate clink, cookie snap. Wearer: \"That one’s yours.\"",
        5,
    ),
    "retro": Scene(
        "Pulling a plain vinyl sleeve out of a crate by a record player.",
        "Tilt up as they recognize a favorite and hurry to the turntable.",
        'They set the record spinning and sway in place.',
        "Sleeve rustle and record crackle. Friend: \"You found it!\"",
        6,
    ),
    "music": Scene(
        "Standing up from the edge of a stage with a guitar resting beside a stool.",
        "Track them as they slide the stool toward a bandmate behind the camera.",
        "They bring the guitar onto their knee and strum the first chord. Follow the hand.",
        "Footsteps, guitar chord. Wearer: \"From the top?\"",
        4,
    ),
    "humor": Scene(
        "Reaching for the last slice of pizza in a box, already looking at the friend filming.",
        "Dip toward the box as the friend catches the wearer in the act. They hesitate.",
        "The wearer slides the whole box our way with mock solemnity, then takes it back.",
        "Cardboard rustle. Friend: \"Seriously?\" Wearer: \"Too slow!\"",
        4,
    ),
    "everyday": Scene(
        "In a hallway, reaching back to hold a swinging door, already stepping outside.",
        "Follow the wearer as they double back to keep the door open for us.",
        "Walk through together. They hurry ahead and turn back to lead the way.",
        "Latch click, street sound. Wearer: \"Coming?\"",
        5,
    ),
    "errands": Scene(
        "At the market, catching an orange rolling toward the edge of a stall, tote hanging at the hip.",
        "Track their quick catch and follow as they turn toward us with the orange.",
        "They drop it into the tote and lead us down the aisle. The phone turns to follow.",
        "Market chatter, paper bag crinkle. No dialogue.",
        6,
    ),
    "reading": Scene(
        "At a cafe, sliding an open paperback and a bookmark toward an empty seat.",
        "Approach as the reader snaps the book shut to protect the ending, then looks up at us.",
        "They pull out the next chair and slide the closed book across to us.",
        "Pages flutter. Friend: \"How does it end?\" Reader: \"Read it!\"",
        4,
    ),
}

TOPICS = (
    ("memorial", "memorial remembrance tribute bereavement rip"),
    ("books", "book books bookish reader reading librarian"),
    ("faith", "faith christian jesus scripture bible church"),
    ("wildlife", "hippo hippos wildlife zoo safari"),
    ("school", "teacher classroom school graduation graduate"),
    ("music", "music guitar concert band musician"),
    ("pets", "dog dogs cat cats puppy kitten canine rescue"),
    ("coffee", "coffee latte espresso caffeine"),
    ("outdoors", "hike hiking camping"),
    ("ride", "bicycle cycling cyclist"),
    ("gaming", "gaming gamer videogame"),
    ("birthday", "birthday"),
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
    topic = topic or (theme if theme in SCENES else "everyday")
    occasion = next((k for k, cues, _ in OCCASIONS if words.intersection(cues.split())), "general")
    if topic == "memorial" or {"forever", "hearts"} <= words or {"in", "memory"} <= words:
        topic, occasion = "memorial", "remembrance"
    score = hashlib.sha256(f"{MOTION}|{identity}|{topic}|{occasion}".encode()).digest()
    scene = topic
    if topic == "memorial" and not words.intersection({"hippo", "fiona"}):
        scene = "tribute"
    if topic == "everyday":
        scene = "romance" if occasion == "valentine" else ("errands", "everyday")[score[0] % 2]
    if topic == "books" and "language" not in words and score[0] % 2:
        scene = "reading"
    # A game is a visual feature, not a synonym for a religious shirt.
    if topic == "faith" and ({"tic", "tac", "toe"} <= words or "tictactoe" in words):
        scene = "game"
    return topic, occasion, scene


def opening(scene):
    return (
        "Candid vertical 9:16 iPhone rear-camera still for the first frame of a real-time video. Re-stage the SAME adult in the supplied CAM on-body image. Keep face, hair, skin, body, tee fit, shirt color, and exact original printed artwork from that on-body reference. No art redrawing or mirroring. "
        + BODY + SCENES[scene].frame
        + " Capture an action already underway, gaze on the event, never posing. Handheld 1x phone perspective from a close friend, ordinary daylight, lived-in surroundings. Show the whole head, natural shoulders and full tee through hem with margin. Unobstructed legible ink at its original size and position. Keep hands and props at the side or below the print. No other visible people, extra writing, brand marks, captions, filters, synthetic blur or collage. " + RULE
    )


def brief(theme, *, reviewed_scene=None, **labels):
    topic, occasion, scene = direction(theme, **labels)
    if reviewed_scene is not None:
        # Only an individually reviewed operator brief may identify art invisible in metadata.
        if reviewed_scene != scene and not (reviewed_scene == "game" and topic == "faith"):
            raise ValueError("scene conflicts with product")
        scene = reviewed_scene
    frame, event, payoff, audio, start = SCENES[scene]
    end = start + 2
    script = (
        f"9:16 15s candid iPhone rear camera, handheld by a friend, 1x speed. "
        "Open mid-action with the supplied image. Casual daylight, normal depth, slight step bob, "
        "small delayed wrist corrections. No slow motion, gimbal, digital zoom, posing or sales pitch. "
        f"{BODY}0-{start}s FULL SHIRT. {event} "
        f"HARD CUT at {start}s. {start}-{end}s DESIGN CLOSE-UP on moving fabric. "
        "Instant cut. Frame below neckline through bottom of print, all ink and fabric margins visible. Hands clear. "
        f"HARD CUT at {end}s. {end}-15s pick up the action in a wider view. {payoff} "
        f"Location sound only. {audio} No other dialogue, narration, music or sighs. "
        "Same adult, face, anatomy, wardrobe, props and place. Match every printed letter, illustration, "
        "color, size and placement. No captions, dissolves, double exposure, freeze or morph. " + RULE
    )
    return script, {"motion": MOTION, "topic": topic, "occasion": occasion,
                    "scene": scene, "plannedCutsSeconds": [start, end],
                    "openingSha": hashlib.sha256(opening(scene).encode()).hexdigest(),
                    "promptSha": hashlib.sha256(script.encode()).hexdigest()}


def prompt(theme: str, **labels) -> str:
    return brief(theme, **labels)[0]


def plan(job, theme, *, reviewed_scene=None):
    script, meta = brief(theme, title=job.title, keyword=job.keyword,
                         identity=f"{job.listing_key}:{job.artwork_sha256}",
                         reviewed_scene=reviewed_scene)
    return {**meta, "referenceImagePrompt": opening(meta["scene"]), "prompt": script,
            "source": "approved_cam_on_body_only", "listingSlot": None,
            "openingReview": "Check the action and props, adult, natural proportions, uncropped exact print and garment."}


def policy():
    return {
        "version": VERSION, "aspectRatio": ASPECT, "resolution": RESOLUTION,
        "duration": DURATION, "targetDurationSeconds": SECONDS,
        "acceptedDurationSeconds": list(BOUNDS), "motion": MOTION,
        "minimumShots": 2, "mandatoryCut": True, "timing": "per_scene",
        "requiredShots": ["full_shirt", "design_close_up_on_shirt"],
        "bodyQaHeader": BODY_HEADER, "shotQaHeader": QA_HEADER, "storyQaHeader": REVIEW_HEADER,
        "instructions": (
            "Prepare the approved CAM on-body image as a separate video-only opening using jencaOpening. "
            "Check opening, cuts and ending for exposed front tags and extra or disconnected limbs. "
            "Watch and listen at normal speed. Hold static posing, monologues, invented lines, "
            "missing action or payoff, wrong props, zoom-only, blended cuts, cropped or drifting ink. "
            "Require a motivated handheld camera, natural sound and a legible entire print. "
            "Report observed frame times and video digest. Never infer approval from prompt or metadata."
        ),
    }
