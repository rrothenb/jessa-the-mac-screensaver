"""Seeds are sentences. The same sentence (ignoring case, spacing and
punctuation) always gives the same starting configuration."""
import hashlib
import re
import secrets

NUMBERS = "two three four five six seven eight nine eleven twelve".split()
ADJECTIVES = """amber silver quiet restless velvet hollow golden crooked patient woolly
copper drowsy bright tangled gentle stubborn paper glass lunar mossy dusty brave
nimble sleepy coral indigo frosty wandering humming tidal""".split()
NOUNS = """herons lanterns pebbles foxes comets violins orchards moths rivers
tortoises bells kites ferns owls marbles harbors clocks sparrows dunes oboes
glaciers beetles meadows ravens tulips anchors cellos otters""".split()
VERBS = """drift gather hum wander scatter linger circle sing tumble glide
whisper orbit dance settle shimmer spiral murmur bloom""".split()
ADVERBS = ("slowly|together|softly|at dusk|in the rain|sideways|forever|politely|"
           "backwards|at noon|underwater|in circles|quietly").split("|")


def normalize(sentence):
    return " ".join(re.findall(r"[a-z0-9']+", sentence.lower()))


def seed_int(sentence):
    return int.from_bytes(hashlib.sha256(normalize(sentence).encode()).digest()[:8], "big")


def random_sentence():
    c = secrets.choice
    return f"{c(NUMBERS)} {c(ADJECTIVES)} {c(NOUNS)} {c(VERBS)} {c(ADVERBS)}"
