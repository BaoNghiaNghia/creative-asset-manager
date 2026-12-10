"""Persist V2 occasion classification per source observation.

PostgreSQL computes the rank on title/keyword writes and backfills existing rows
during the additive STORED column migration. SQLite retains the SQL fallback.
The frozen vocabulary is intentionally not imported from mutable app code.
"""
import re
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0227_etsy_occasion_rank_v2"
down_revision = "0226_etsy_listing_idea_status"
branch_labels = None
depends_on = None

TABLE = "etsy_spy_listings"
COLUMN = "occasion_rank_v2"
INDEX = "ix_etsy_spy_listings_tenant_key_occasion"
FROZEN_GROUPS = (
    ("christmas", "Christmas", ("christmas", "xmas", "santa", "rudolph", "reindeer", "grinch", "north pole", "merry and bright", "elf on the shelf", "sleigh",)),
    ("thanksgiving", "Thanksgiving", ("thanksgiving", "turkey day", "gobble gobble", "friendsgiving",)),
    ("halloween", "Halloween", ("halloween", "spooky", "pumpkin", "trick or treat", "witchy", "haunted", "ghost", "hocus pocus",)),
    ("valentine", "Valentine", ("valentine", "valentines", "galentine", "galentines",)),
    ("super_bowl", "Super Bowl", ("super bowl", "superbowl", "big game sunday",)),
    ("lunar_new_year", "Lunar New Year", ("lunar new year", "chinese new year",)),
    ("new_year", "New Year", ("new year", "new years", "new year s",)),
    ("st_patricks", "St. Patrick's Day", ("st patrick s day", "st patricks day", "saint patrick s day", "saint patricks day", "st paddy s day", "st paddys day",)),
    ("march_madness", "March Madness", ("march madness", "college basketball tournament",)),
    ("easter", "Easter", ("easter", "resurrection sunday",)),
    ("earth_day", "Earth Day", ("earth day",)),
    ("cinco_de_mayo", "Cinco de Mayo", ("cinco de mayo",)),
    ("teacher_appreciation", "Teacher Appreciation", ("teacher appreciation", "thank you teacher",)),
    ("mothers_day", "Mother's Day", ("mother s day", "mothers day", "mothering sunday",)),
    ("graduation", "Graduation", ("graduation", "graduating class", "graduate gift", "grad gift",)),
    ("memorial_day", "Memorial Day", ("memorial day",)),
    ("pride", "Pride Month", ("pride month", "lgbtq pride", "gay pride", "pride parade",)),
    ("fathers_day", "Father's Day", ("father s day", "fathers day",)),
    ("juneteenth", "Juneteenth", ("juneteenth",)),
    ("independence_day", "Independence Day", ("independence day", "fourth of july", "4th of july", "july 4th", "july fourth",)),
    ("back_to_school", "Back to School", ("back to school", "first day of school", "100 days of school", "100th day of school",)),
    ("labor_day", "Labor Day", ("labor day", "labour day",)),
    ("grandparents_day", "Grandparents Day", ("grandparents day", "grandparent s day",)),
    ("breast_cancer_awareness", "Breast Cancer Awareness", ("breast cancer awareness", "pink october",)),
    ("veterans_day", "Veterans Day", ("veterans day", "veteran s day",)),
    ("hanukkah", "Hanukkah", ("hanukkah", "chanukah", "chanukkah", "hanukah",)),
    ("ramadan_eid", "Ramadan & Eid", ("ramadan", "eid mubarak", "eid al fitr", "eid al adha",)),
    ("diwali", "Diwali", ("diwali", "deepavali",)),
    ("dia_de_los_muertos", "Dia de los Muertos", ("dia de los muertos", "día de los muertos", "day of the dead",)),
    ("oktoberfest", "Oktoberfest", ("oktoberfest",)),
    ("summer", "Summer", ("summer vacation", "summer break", "summer vibes",)),
    ("autumn", "Fall / Autumn", ("fall vibes", "autumn vibes", "hello fall", "hello autumn",)),
    ("winter", "Winter", ("winter vacation", "winter vibes", "hello winter",)),
    ("spring", "Spring", ("spring break", "spring vibes", "hello spring",)),
    ("birthday", "Birthday", ("birthday",)),
    ("wedding", "Wedding", ("wedding", "bachelorette", "bridesmaid", "bride to be",)),
    ("anniversary", "Anniversary", ("anniversary",)),
    ("baby", "Pregnancy & Baby", ("pregnancy announcement", "baby shower", "mom to be", "dad to be",)),
    ("retirement", "Retirement", ("retirement", "retired", "retiree",)),
    ("sports", "Sports", ("football", "baseball", "basketball", "soccer", "hockey", "rugby", "volleyball", "buffalo bills", "bulldogs",)),
    ("books", "Books", ("bookworm", "bookish", "books", "reading", "reader", "librarian", "book lover", "book club", "library",)),
    ("gaming", "Gaming", ("video game", "gaming", "gamer", "game day", "level up", "dungeons and dragons", "dnd", "rpg", "xbox",)),
    ("movies", "Movies & TV", ("movie", "film", "cinema", "tv show", "snape", "harry potter", "hobbit", "lord of the rings", "bobs burgers", "bob s burgers", "aragorn", "basgiath",)),
    ("music", "Music", ("music", "concert", "singer", "rock band", "stevie nicks", "tour shirt", "guitar", "song lyric",)),
    ("animals", "Animals", ("frog", "silly goose", "goose", "cat", "dog", "puppy", "kitten", "pet", "bird", "cow", "horse", "duck", "chicken", "otter",)),
    ("crafts", "Crafts", ("sewing", "crochet", "knitting", "quilt", "quilter", "embroidery", "embroider", "crafting",)),
    ("faith", "Faith", ("christian", "jesus", "bible", "scripture", "church", "prayer", "holy spirit", "faith over fear",)),
    ("family", "Family", ("mama", "mom", "mother", "dad", "father", "grandma", "grandpa", "nana", "papa", "family reunion",)),
    ("motivational", "Motivation", ("you can do hard things", "keep going", "be brave", "stay strong", "you are enough", "be kind", "choose joy",)),
)


def rank_sql():
    source = sa.func.lower(sa.func.coalesce(sa.column("title"), "") +
                           sa.literal(" ") + sa.func.coalesce(sa.column("keyword"), ""))
    rules = []
    for rank, (_code, _label, phrases) in enumerate(FROZEN_GROUPS):
        pattern = r"(^|[^a-z0-9])(" + "|".join(
            re.escape(phrase).replace(r"\ ", "[^a-z0-9]+") for phrase in phrases
        ) + r")([^a-z0-9]|$)"
        rules.append((source.regexp_match(pattern), rank))
    expr = sa.case(*rules, else_=len(FROZEN_GROUPS))
    return str(expr.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def upgrade():
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Fail atomically rather than waiting indefinitely behind live writers.
        op.execute("SET LOCAL lock_timeout = '3s'")
        op.execute("SET LOCAL statement_timeout = '45s'")
        op.add_column(TABLE, sa.Column(COLUMN, sa.SmallInteger(),
                                       sa.Computed(rank_sql(), persisted=True), nullable=True))
    else:
        op.add_column(TABLE, sa.Column(COLUMN, sa.SmallInteger(), nullable=True))
    op.create_index(INDEX, TABLE, ["tenant_id", "listing_key", COLUMN])


def downgrade():
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, COLUMN)
