"""Bounded scene cues for one-person Jenca clips. Never pass listing copy to an image model."""
import re

from app.modules.muse_bridge import jenca_story as story

PROFILE = "occasion_v1"
# Keep props well away from the print. All action comes from the adult and the location.
# Each cue is (background, ambient sound, reaction).
CUES = {
    "remembrance": ("a quiet sunlit botanical garden walkway lined with soft greenery", "soft footsteps on stone and gentle breeze", "a calm reflective gaze"),
    "mothers_day": ("a sunlit neighborhood avenue sidewalk with blooming flower planters", "light footsteps on pavement and morning breeze", "a warm gentle half-smile"),
    "fathers_day": ("a sunlit tree-lined park promenade in crisp natural daylight", "steady sneaker steps and warm outdoor breeze", "a composed proud nod"),
    "valentine": ("a bright sunlit courtyard boulevard with soft floral greenery", "unhurried footsteps and soft street breeze", "a soft understated half-smile"),
    "birthday": ("a sunny downtown boutique sidewalk with warm blurred storefronts", "clean sneaker footsteps and light city ambience", "a light warm expression"),
    "graduation": ("a sunlit campus courtyard walkway beside stone arches", "steady footsteps on stone and rustling leaves", "a quiet proud nod"),
    "wedding": ("a sunlit garden promenade path bordered by manicured hedges", "light footsteps on gravel and soft garden air", "a quiet fond expression"),
    "christmas": ("a crisp winter-sunlit avenue sidewalk with evergreen planters", "clean footsteps on pavement and cotton rustle", "a warm relaxed look"),
    "halloween": ("a crisp autumn tree-lined sidewalk scattered with dry fall leaves", "footsteps over dry autumn leaves and cool air", "a wry playful smirk"),
    "easter": ("a sunny spring park walkway bordered by pastel blossoms", "light footsteps on path and gentle spring breeze", "a bright relaxed half-smile"),
    "thanksgiving": ("a warm golden-daylight autumn park path lined with maple trees", "steady footsteps and crisp autumn leaf rustle", "a calm appreciative nod"),
    "independence": ("a bright summer boardwalk promenade in clear natural daylight", "steady footsteps on wood planks and summer air", "an easy confident nod"),
    "family": ("a sunlit residential tree-lined sidewalk in soft morning light", "relaxed footsteps on pavement and gentle breeze", "a warm grounded half-smile"),
    "marina": ("a sunlit wooden marina boardwalk stretching beside calm water", "footsteps on wooden planks and gentle water", "a relaxed knowing half-smile"),
    "golf": ("a sunny golf-course clubhouse walkway beside manicured turf", "steady footsteps on paved path and light breeze", "a wry understated nod"),
    "moon": ("a quiet early-evening promenade sidewalk in soft twilight daylight", "unhurried footsteps on pavement and cool air", "a calm upward glance that settles"),
    "pets": ("a sunlit neighborhood park walkway with open green lawn depth", "easy sneaker steps on paved path and light air", "a warm affectionate half-smile"),
    "art": ("a sunlit arts-district brick sidewalk with soft gallery bokeh", "steady footsteps on brick pavement and cotton rustle", "a thoughtful focused nod"),
    "tea": ("a quiet sunlit courtyard stone walkway beside bamboo greenery", "calm footsteps on stone tiles and light breeze", "a calm peaceful expression"),
    "science": ("a bright sunlit modern campus plaza walkway with glass bokeh", "crisp footsteps on plaza stone and open air", "a curious eyebrow lift"),
    "books": ("a sunlit historic arcade walkway beside blurred bookshop windows", "unhurried footsteps on stone pavement and soft air", "a quiet pleased half-smile"),
    "faith": ("a quiet sun-dappled garden walkway in soft natural daylight", "calm footsteps on path and distant leaves", "a serene grounded expression"),
    "wildlife": ("a sunny nature boardwalk trail beside calm water and reeds", "steady footsteps on trail planks and light breeze", "a curious observant glance"),
    "school": ("a sunlit brick campus walkway lined with shade trees", "easy footsteps on brick path and morning air", "a warm encouraging nod"),
    "music": ("a sunlit downtown record-row sidewalk with warm urban bokeh", "steady sneaker steps on pavement and cotton rustle", "a subtle rhythmic nod"),
    "coffee": ("a sunlit outdoor cafe sidewalk promenade in morning daylight", "easy footsteps on pavement and quiet street air", "a relaxed morning half-smile"),
    "outdoors": ("a sunny open woodland trail corridor in clear natural daylight", "steady trail footsteps and breeze through foliage", "a refreshed calm look"),
    "ride": ("a sunny urban greenway path with open tree-lined depth", "steady footsteps on paved path and outdoor breeze", "an easy ready-to-roll nod"),
    "gaming": ("a sunlit urban plaza promenade with clean architectural depth", "crisp sneaker steps on plaza pavement and breeze", "a wry playful nod"),
    "sports": ("a sunlit stadium-park walkway near an open recreation field", "upbeat sneaker steps on walkway and crisp breeze", "a calm confident nod"),
    "retro": ("a sunlit vintage main-street sidewalk with warm brick bokeh", "relaxed footsteps on sidewalk and cotton rustle", "a warm nostalgic half-smile"),
    "humor": ("a sunlit neighborhood sidewalk corridor with soft street bokeh", "casual sneaker footsteps on pavement and breeze", "a deadpan look that softens slightly"),
    "everyday": ("a sunlit open urban sidewalk walkway with soft background bokeh", "clean sneaker footsteps and subtle cotton rustle", "a calm natural expression"),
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
    if re.search(r"\b(mother|father)['\u2019]?s?[- ]+day\b", title, re.I):
        occasion = "mothers_day" if re.search(r"\bmother['\u2019]?s?[- ]+day\b", title, re.I) else "fathers_day"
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
