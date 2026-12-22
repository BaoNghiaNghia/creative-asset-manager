"""Vertical Jenca creative brief. Never forward listing copy or Muse motion prompts."""
from .adult_subject import RULE

VERSION = "CAM_JENCA_VERTICAL_15_V2"
ASPECT = "9:16"
SECONDS = 15
DURATION = f"{SECONDS}s"
RESOLUTION = "720p"
BOUNDS = (SECONDS - 0.25, SECONDS + 0.25)
QA_HEADER = "X-CAM-Jenca-Shot-QA"

# Controlled theme from CAM's existing artwork/listing story classifier.
# The actual motif and setting come from the approved on-body reference.
BEATS = {
    "birthday": ("Catch a birthday surprise just off camera", "break into a delighted, knowing grin"),
    "holiday": ("Notice a festive detail already in the scene", "look back with a warm holiday smile"),
    "outdoors": ("Pause to take in the view", "look up again, ready to set off"),
    "coffee": ("Ease into a quiet morning break", "relax the shoulders with a contented smile"),
    "pets": ("React to a familiar sound near the floor", "give an affectionate little nod downward"),
    "sports": ("Watch the last seconds of a close game off camera", "celebrate with a quiet victory nod"),
    "gaming": ("Look up after a tense round", "give the camera a small triumphant grin"),
    "ride": ("Glance toward the route ahead", "settle into a confident ready-to-go stance"),
    "family": ("Acknowledge a familiar voice off camera", "respond with a warm, proud smile"),
    "romance": ("Meet an unseen loved one's gaze", "share a shy smile with the camera"),
    "retro": ("Catch a reminder of a favorite old memory", "smile as recognition dawns"),
    "music": ("Pick up a familiar rhythm", "nod once to the beat"),
    "humor": ("Hold a playful deadpan expression", "let the joke land with a spontaneous grin"),
}
DEFAULT = ("Notice the camera and glance at the shirt", "look back up with quiet pride")


def prompt(theme: str) -> str:
    opening, ending = BEATS.get(theme, DEFAULT)
    return (
        f"One {SECONDS}-second vertical {ASPECT} photoreal smartphone UGC video. "
        "Create a small, believable story around the actual visible motif in the supplied "
        "photo. Use the existing setting. Make the print the reason for the reaction. "
        "Three moving shots with two clean hard cuts, no continuous zoom or dissolve. "
        f"0-5s FULL SHIRT. Start in the approved pose, head through thighs. {opening}. "
        "Keep both sleeves, collar, hem and entire print unobstructed. "
        "HARD CUT at 5s. 5-10s DESIGN CLOSE-UP. Fill the frame with the complete print "
        "on the worn shirt, with a narrow fabric margin on all sides. Hold it sharp "
        "and legible as the cotton moves subtly with the body. No flat art insert. "
        f"HARD CUT at 10s. 10-15s RETURN. Match the opening full-shirt framing and {ending}. "
        "Keep the same adult, natural anatomy, shirt color, light and location. "
        "Preserve every printed letter, illustration, ink color, scale and placement "
        "on the fabric across cuts. Only the camera framing changes at the edits. "
        "No extra people, new props, overlays, captions, logos, frozen padding or loops. "
        + RULE
    )


def policy():
    return {
        "version": VERSION, "aspectRatio": ASPECT, "resolution": RESOLUTION,
        "duration": DURATION, "targetDurationSeconds": SECONDS,
        "acceptedDurationSeconds": list(BOUNDS),
        "minimumShots": 2, "mandatoryCut": True, "plannedCutsSeconds": [5, 10],
        "requiredShots": ["full_shirt", "design_close_up_on_shirt"],
        "shotQaHeader": QA_HEADER,
        "instructions": (
            "For Jenca only, use the approved vertical hero. CAM supplies the edited "
            "story prompt in place of Muse's single framing and timing instructions. "
            "Review the actual video for the whole shirt, a distinct hard cut, a readable "
            "close-up on fabric, exact design and continuity. Report observed millisecond "
            "timestamps with the output digest. Defer if uncertain. Never infer QA from "
            "the prompt, planned cuts or MP4 metadata."
        ),
    }
