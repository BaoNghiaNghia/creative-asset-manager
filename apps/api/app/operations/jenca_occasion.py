"""Bounded scene cues for one-person Jenca clips. Never pass listing copy to an image model."""
import re

from app.modules.muse_bridge import jenca_story as story

PROFILE = "occasion_v1"
# Keep props well away from the print. All action comes from the adult and the location.
# Each cue is (background, ambient sound, restrained micro-reaction).
CUES = {
    "remembrance": ("a still garden with a distant white flower", "a soft breeze", "a quiet reflective gaze"),
    "mothers_day": ("a Mother's Day brunch porch with a small bouquet", "birds and distant dishes", "a brief soft closed-lip half-smile"),
    "fathers_day": ("a Father's Day backyard cookout with a distant picnic table", "gentle grill sizzle", "a calm proud nod"),
    "valentine": ("a sunlit flower shop corner with pink and red roses", "a soft door chime", "a brief gentle closed-lip half-smile"),
    "birthday": ("a daylight birthday table with blurred pastel balloons", "a soft party chime", "a brief warm nod"),
    "graduation": ("a campus courtyard with a graduation cap on a bench", "leaves rustling", "a steady proud nod"),
    "wedding": ("a garden celebration with an ivory floral arch", "soft garden birds", "a brief fond closed-lip half-smile"),
    "christmas": ("a daylight Christmas room corner with pine greenery", "a distant bell", "a brief warm closed-lip half-smile"),
    "halloween": ("an autumn porch with carved pumpkins", "crunching leaves", "a subtle wry eyebrow lift"),
    "easter": ("a spring garden with a pastel Easter basket", "songbirds", "a calm pleasant nod"),
    "thanksgiving": ("a daylight fall dining room with a harvest centerpiece", "soft dish sounds", "a quiet appreciative nod"),
    "independence": ("a summer picnic with red, white and blue bunting", "a light breeze", "a relaxed confident nod"),
    "family": ("a sunlit family kitchen with wildflowers", "birds outside", "a brief warm nod"),
    "marina": ("a marina with softly blurred sailboats", "water lapping", "a subtle deadpan nod"),
    "golf": ("a sunny green with a distant flag", "a distant golf swing", "a dry wry nod"),
    "moon": ("a blue-hour porch with a rising moon and soft front light", "evening crickets", "a quiet upward glance"),
    "pets": ("a dog-friendly park with a distant bench", "a faint collar jingle", "a gentle fond nod"),
    "art": ("a sunlit art studio with brushes on a shelf", "a brush tapping a jar", "a calm focused nod"),
    "tea": ("a sunlit tea counter with a warm ceramic teapot", "a cup settling on a saucer", "a calm relaxed breath"),
    "science": ("a bright study with a microscope on a shelf", "a clock ticking", "a curious eyebrow lift"),
    "books": ("a sunlit bookshop corner with blurred shelves", "turning pages", "a quiet absorbed nod"),
    "faith": ("a quiet garden with sunbeams through trees", "distant bells", "a calm peaceful gaze"),
    "wildlife": ("a nature trail beside a pond", "reeds rustling", "a curious steady glance"),
    "school": ("a daylight classroom with pencils on a distant desk", "a school bell", "a calm encouraging nod"),
    "music": ("a daylight rehearsal room with a guitar on a stand", "a soft guitar chord", "a small rhythmic nod"),
    "coffee": ("a sunlit cafe counter with a distant espresso machine", "soft espresso steam", "a quiet satisfied nod"),
    "outdoors": ("a sunny woodland trail", "rustling foliage", "a calm refreshed breath"),
    "ride": ("a park path with a bicycle parked behind", "a bicycle bell", "an unhurried focused look"),
    "gaming": ("a daylight tabletop game corner with a wooden board", "subtle tile clicks on wood", "a dry knowing nod"),
    "sports": ("an empty sideline with distant bleachers", "a bouncing ball", "a steady composed nod"),
    "retro": ("a sunlit vintage record corner", "soft vinyl crackle", "a calm nostalgic glance"),
    "humor": ("a sunlit neighborhood cafe table", "a soft cup clink", "a subtle deadpan nod"),
    "everyday": ("the original setting with natural 5200K daylight", "soft local ambience", "a calm relaxed nod"),
}
MOTIFS = (
    ("marina", "boat boating docking dockfather sailing marina"),
    ("golf", "golf golfing golfer"),
    ("moon", "moon moonlight howling"),
    ("science", "scientist science chemistry physics photosynthesis botany nasa wormhole astronomy"),
    ("tea", "tea teapot iroh"),
    ("art", "art artist painting painter gogh"),
    ("family", "mama mommy mom grandma dad daddy grandpa family"),
    ("pets", "dachshund terrier bulldog frenchie dog dogs cats cat meow meowied"),
    ("sports", "football soccer baseball basketball pickleball"),
    ("books", "books bookish reading librarian"),
    ("faith", "jesus christian church bible prayer pastor"),
    ("wildlife", "hippo zoo wildlife bird goose"),
    ("music", "music musician guitar concert"),
    ("school", "school teacher"),
    ("coffee", "coffee espresso latte"),
    ("outdoors", "hiking camping national park cryptid trail fishing"),
    ("gaming", "mahjong chess boardgame controller arcade"),
    ("humor", "funny humor joke sarcastic"),
    ("retro", "retro vintage"),
)


def cue_for(job, theme):
    title, keyword = (s[:700] if isinstance(s, str) else "" for s in (job.title, job.keyword))
    words = set(re.findall("[a-z0-9]+", title.lower()))
    effective_keyword = "" if len(words) >= 2 else keyword
    topic, occasion, scene = story.direction(theme, title=title, keyword=effective_keyword,
                                            identity=f"{job.listing_key}:{job.artwork_sha256}")
    if topic == "memorial":
        return topic, "remembrance", scene, "remembrance"
    # Generic gift terms in SEO tails should not displace a specific event or title motif.
    if re.search(r"\b(mother|father)['’]?s?[- ]+day\b", title, re.I):
        occasion = "mothers_day" if re.search(r"\bmother['’]?s?[- ]+day\b", title, re.I) else "fathers_day"
    elif "thanksgiving" in words:
        occasion = "thanksgiving"
    elif "july" in words and words.intersection({"4th", "fourth"}):
        occasion = "independence"
    motif = next((key for key, terms in MOTIFS if words.intersection(terms.split())), None)
    fallback = topic if topic in CUES else "everyday"
    if motif in (None, "retro", "humor") and fallback not in ("everyday", "humor", "retro"):
        motif = fallback
    key = occasion if occasion in CUES else motif or fallback
    return topic, occasion, scene, key
