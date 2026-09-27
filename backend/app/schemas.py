"""JSON schemas Claude must follow (passed via --json-schema).

IDs connect everything:
  character id  "leylin"        who someone is (used for speakers)
  look id       "leylin_v1"     how they look right now (used for drawing). Looks
                                are never edited; a changed appearance or outfit
                                becomes a new look based on the previous one.
"""

_str = {"type": "string"}
_strs = {"type": "array", "items": _str}

LOOK = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "<character_id>_v<n>, e.g. leylin_v1"},
        "based_on": {"type": ["string", "null"], "description": "previous look id this one derives from, or null"},
        "reason": {"type": "string", "description": "why this look exists (e.g. 'academy uniform', 'after the time skip')"},
        "appearance_tags": {
            "type": "string",
            "description": "comma-separated danbooru tags for SDXL anime models: FIXED physical traits "
            "only (1boy/1girl, age look, hair color+length+style, eye color, skin, build, face marks). "
            "No clothing, no temporary injuries.",
        },
        "outfit_tags": {
            "type": "string",
            "description": "worn clothing + accessories tags for this look, in the series' era. No weapons "
            "or other items that would be held in the hands.",
        },
        "entries": {
            "type": "array", "items": _str,
            "description": "ids of bible entries this look shows: the character's race, the faction whose "
            "uniform or insignia they wear, items they wear or carry",
        },
    },
    "required": ["id", "based_on", "reason", "appearance_tags", "outfit_tags", "entries"],
}

CHARACTER = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "stable snake_case character id"},
        "name": _str,
        "aliases": _strs,
        "role": {"type": "string", "enum": ["main", "supporting", "minor"]},
        "gender": _str,
        "age": {
            "type": "string",
            "description": "age as the text states it (e.g. '15', '13-14'), else an estimate like 'about 14'",
        },
        "personality": _str,
        "looks": {"type": "array", "items": LOOK, "minItems": 1},
    },
    "required": ["id", "name", "role", "gender", "age", "looks"],
}

# In the initial bible, characters also say where they first appear, so a look can later
# be redesigned from the chapter that describes it.
BIBLE_CHARACTER = {
    **CHARACTER,
    "properties": {
        **CHARACTER["properties"],
        "first_chapter": {
            "type": "integer",
            "description": "number of the chapter where this character first appears or is first described",
        },
    },
    "required": [*CHARACTER["required"], "first_chapter"],
}

# A redesigned look: its id and base stay; only the description is rewritten.
LOOK_REDESIGN = {
    "type": "object",
    "properties": {k: LOOK["properties"][k] for k in ("reason", "appearance_tags", "outfit_tags")},
    "required": ["reason", "appearance_tags", "outfit_tags"],
}

# A location in one light (time of day, light source, weather). Each gets its own location sheet,
# reused by every scene in that place and light, across chapters.
LIGHTING = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "short snake_case id, e.g. day, night, candlelight, sunset"},
        "tags": {
            "type": "string",
            "description": "SDXL tags for time of day, light sources, light color, weather and atmosphere "
            "(e.g. 'daytime, sunlight through plank gaps, warm light, dust motes')",
        },
    },
    "required": ["id", "tags"],
}

LOCATION = {
    "type": "object",
    "properties": {
        "id": _str, "name": _str,
        "tags": {"type": "string", "description": "SDXL tags for the place itself: architecture, materials, "
                 "layout, furniture. No lighting (that is per lighting) and no people."},
        "entries": {"type": "array", "items": _str,
                    "description": "ids of bible entries always seen in this place (a faction's banner, "
                    "a sealed artifact); drawn before it"},
        "lightings": {"type": "array", "items": LIGHTING, "minItems": 1,
                      "description": "the lights this place is seen in, starting with the most common"},
        "other_setting": {
            "type": "boolean",
            "description": "true only if this place belongs to another world or era than the series "
            "(e.g. a modern past-life memory in a medieval story); its panels skip the setting tags",
        },
    },
    "required": ["id", "name", "tags", "entries", "lightings"],
}

# Bible entries besides characters and locations, like a glossary with pictures: category ->
# (what belongs in it, what its tags describe, what its sub-kind is or None). Entries usually
# belong to no one, but can have an owner (a character's sword, a faction's secret art).
CATEGORIES = {
    "items": ("important objects that recur or drive the plot: artifacts, signature weapons, devices, "
              "heirlooms, magic tools. Not everyday props",
              "the image model's plain word for it first (sword, ring, bottle), then shape, material, color, "
              "size, markings, glow. A thing the text describes in plain words is the common object of its era: "
              "plain, without gems, ornaments or glow the text doesn't give it", None),
    "abilities": ("skills, magic, spells, techniques, bloodlines, cultivation or battle arts",
                  "how it looks when used: visual effect, colors, shapes, magic circles, particles, aura",
                  "magic, skill, technique, bloodline, ..."),
    "factions": ("organizations and groups: families, academies, guilds, sects, orders, kingdoms",
                 "how a member shows it: uniform, robes, colors, emblem, insignia", None),
    "races": ("peoples and species of people besides ordinary humans: elves, dwarves, beastkin, demons",
              "physical traits of a typical member: sex tag first if typical, ears, skin, eyes, horns, tail, "
              "build", None),
    "monsters": ("magical beasts, demons, undead and other dangerous creatures",
                 "species, size, body shape, skin/fur/scales/feathers, colors, eyes, distinctive features", None),
    "animals": ("ordinary or tamed animals that matter: mounts, pets, familiars",
                "species, size, body shape, fur/feathers/scales, colors, eyes, distinctive features", None),
    "materials": ("rare materials the story uses or trades: herbs, ores, crystals, potion ingredients, "
                  "monster parts", "the image model's plain word for it first (berries, herb, ore, crystal), "
                  "then form, color, texture, glow", None),
    "others": ("anything else visual that recurs and fits none of the above: system windows, status "
               "panels, seals, curses, marks", "how it looks, no more elaborate than the text describes it",
               "system window, seal, ..."),
}


# Categories whose entries only get a picture when they have a look of their own: a sword style or a
# breathing method shows in how a person moves, and panels draw it from the tags where it is used.
PICTURE = {
    "abilities": "true only if using it makes something visible of its own (a glowing aura, a magic circle, "
                 "a hologram, a summoned weapon); its picture shows someone using it. false if it only shows "
                 "in how the user moves, fights or looks (a breathing method, a sword style, footwork, a "
                 "strength boost)",
    "others": "true if it has a look of its own worth a reference picture (a system window, a seal, a mark), "
              "false if it is only seen through the people it affects",
}


# A system window or hologram is flat and seen straight on, so its picture can be pasted over every
# panel that shows it and look the same each time, instead of being redrawn by the image model.
OVERLAY = ("true for a flat screen overlay seen straight on: a system window, status panel, HUD or "
           "hologram display. Its picture is drawn once and pasted over the panels that show it. false "
           "for anything in the scene itself (a seal on a door, a curse mark on skin)")


def _entry(category: str, first_chapter: bool = False) -> dict:
    what, tags, kind = CATEGORIES[category]
    props = {
        "id": {"type": "string", "description": "stable snake_case id, unique across the whole bible"},
        "name": _str,
        "description": {"type": "string", "description": "what it is and why it matters to the story"},
        "owner": {"type": ["string", "null"],
                  "description": "id of the character or faction it belongs to, or null if it belongs to no one"},
        "tags": {"type": "string", "description": f"SDXL tags for how it looks: {tags}. No background."},
        "parts": {"type": "array", "items": _str,
                  "description": "ids of other, smaller bible entries it is made of or shows (an item's "
                  "material, a faction member's race, a monster's ability); drawn before it"},
    }
    if kind:
        props["kind"] = {"type": "string", "description": f"sub-kind, e.g. {kind}"}
    if category in PICTURE:
        props["picture"] = {"type": "boolean", "description": PICTURE[category]}
    if category == "others":
        props["overlay"] = {"type": "boolean", "description": OVERLAY}
    if first_chapter:
        props["first_chapter"] = {"type": "integer", "description": "number of the chapter where it first appears"}
    return {"type": "object", "description": what, "properties": props, "required": list(props)}


BIBLE = {
    "type": "object",
    "properties": {
        "title": _str,
        "genre": _str,
        "synopsis": _str,
        "style": {
            "type": "object",
            "properties": {
                "description": _str,
                "positive_prefix": {"type": "string", "description": "SDXL tags prepended to every panel"},
                "setting_tags": {
                    "type": "string",
                    "description": "SDXL tags for the world's era and culture, added to every character "
                    "sheet and panel (e.g. 'medieval, european fantasy, medieval clothes')",
                },
                "setting_negative": {
                    "type": "string",
                    "description": "tags for things that don't exist in this world (e.g. for a medieval "
                    "world: 'modern clothes, jeans, blazer, necktie, t-shirt, sneakers, zipper, car, gun')",
                },
                "negative": _str,
                "palette": _str,
            },
            "required": ["description", "positive_prefix", "setting_tags", "setting_negative", "negative"],
        },
        "characters": {"type": "array", "items": BIBLE_CHARACTER},
        "locations": {"type": "array", "items": LOCATION},
        **{c: {"type": "array", "items": _entry(c, first_chapter=True)} for c in CATEGORIES},
        "glossary": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"term": _str, "meaning": _str},
                "required": ["term", "meaning"],
            },
        },
    },
    "required": ["title", "style", "characters", "locations"],
}

# Per-chapter notes a small local model takes before designing the bible from all of them.
CHAPTER_NOTES = {
    "type": "object",
    "properties": {
        "characters": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": _str,
                    "aliases": _strs,
                    "gender": _str,
                    "age": {"type": "string", "description": "age as the text states it, or 'unknown'"},
                    "appearance": {"type": "string", "description": "physical looks stated or implied in the text"},
                    "outfit": {"type": "string", "description": "clothing, armor and accessories worn"},
                    "personality": _str,
                    "importance": {"type": "string", "enum": ["main", "supporting", "minor"]},
                },
                "required": ["name", "age", "appearance", "outfit", "importance"],
            },
        },
        "locations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"name": _str, "look": {"type": "string", "description": "what the place looks like"}},
                "required": ["name", "look"],
            },
        },
        "things": {
            "type": "array",
            "description": "important items, abilities, factions, races, monsters, animals, materials and "
            "other recurring visual things",
            "items": {
                "type": "object",
                "properties": {
                    "name": _str,
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "look": {"type": "string", "description": "what it looks like"},
                    "meaning": {"type": "string", "description": "what it is, whose it is and why it matters"},
                },
                "required": ["name", "category", "look", "meaning"],
            },
        },
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"term": _str, "meaning": _str},
                "required": ["term", "meaning"],
            },
        },
        "tone": {"type": "string", "description": "genre, setting and mood of this chapter in one sentence"},
    },
    "required": ["characters", "locations", "terms", "tone"],
}

BUBBLE = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["speech", "thought", "shout", "whisper", "narration", "system", "sfx"]},
        "speakers": {
            "type": "array",
            "items": _str,
            "description": "character ids speaking (several = said together). Empty for narration/system/sfx.",
        },
        "text": _str,
    },
    "required": ["type", "speakers", "text"],
}

CAST = {
    "type": "object",
    "properties": {
        "look": {"type": "string", "description": "look id of a character visible in the panel"},
        "position": {"type": "string", "enum": ["left", "center", "right"]},
        "pose": {"type": "string", "description": "tags for this character's pose + expression"},
    },
    "required": ["look", "position", "pose"],
}

EXTRA = {
    "type": "object",
    "properties": {
        "tags": {
            "type": "string",
            "description": "tags for one unnamed person not in the bible: 1boy/1girl first, then age look, "
            "hair, outfit, pose (e.g. '1boy, teenage boy, freckles, red hair, travel clothes, running')",
        },
        "position": {"type": "string", "enum": ["left", "center", "right"]},
    },
    "required": ["tags", "position"],
}

# A continuous stretch of the chapter in one place and light; all its panels share them.
SCENE = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "description": "scene id within the chapter: s1, s2, ..."},
        "location": {"type": "string", "description": "location id (from the bible or new_locations)"},
        "lighting": {"type": "string", "description": "lighting id of that location; reuse an existing one "
                     "when it fits, or a new snake_case id"},
        "lighting_tags": {"type": "string", "description": "the lighting's tags (copied when it exists)"},
        "description": {"type": "string", "description": "what happens in the scene, for humans"},
    },
    "required": ["id", "location", "lighting", "lighting_tags"],
}

CREATURE = {
    "type": "object",
    "properties": {
        "entry": {"type": "string", "description": "id of a monster or animal entry of the bible"},
        "position": {"type": "string", "enum": ["left", "center", "right"]},
        "pose": {"type": "string", "description": "tags for its pose and action (e.g. 'lunging, snarling')"},
    },
    "required": ["entry", "position", "pose"],
}

PANEL = {
    "type": "object",
    "properties": {
        "shot": {"type": "string", "enum": ["establishing", "wide", "medium", "close-up", "extreme close-up", "over-the-shoulder", "action"]},
        "scene": {"type": "string", "description": "id of the scene this panel belongs to"},
        "cast": {"type": "array", "items": CAST, "maxItems": 3, "description": "visible characters, left to right"},
        "extras": {
            "type": "array", "items": EXTRA, "maxItems": 2,
            "description": "visible unnamed or one-off people who are not in the bible",
        },
        "creatures": {
            "type": "array", "items": CREATURE, "maxItems": 2,
            "description": "visible monsters and animals of the bible, left to right; drawn from their "
            "bible picture like the cast from theirs",
        },
        "entries": {
            "type": "array", "items": _str, "maxItems": 3,
            "description": "ids of bible entries (items, abilities, factions, races, monsters, animals, "
            "materials, others) visible in the panel; their tags are added to the prompt",
        },
        "action": {"type": "string", "description": "what happens, for humans"},
        "art_prompt": {
            "type": "string",
            "description": "SDXL tags for camera angle, composition, the part of the place in view, and "
            "effects. Do NOT repeat the scene's location or lighting, character looks, people counts "
            "(1boy, solo), or style tags; they are added from the scene, cast and extras.",
        },
        "bubbles": {"type": "array", "items": BUBBLE, "maxItems": 4},
    },
    "required": ["shot", "scene", "cast", "extras", "creatures", "entries", "action", "art_prompt", "bubbles"],
}

SCRIPT = {
    "type": "object",
    "properties": {
        "chapter_title": _str,
        "summary": _str,
        "bible_update": {
            "type": "object",
            "description": "Written BEFORE the panels: everything new the panels will reference.",
            "properties": {
                "new_characters": {"type": "array", "items": CHARACTER},
                "new_looks": {
                    "type": "array",
                    "description": "new looks for EXISTING characters (never edit old looks)",
                    "items": {
                        "type": "object",
                        "properties": {"character_id": _str, "look": LOOK},
                        "required": ["character_id", "look"],
                    },
                },
                "new_locations": {"type": "array", "items": LOCATION},
                **{f"new_{c}": {"type": "array", "items": _entry(c)} for c in CATEGORIES},
                "new_glossary": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"term": _str, "meaning": _str},
                        "required": ["term", "meaning"],
                    },
                },
            },
            "required": ["new_characters", "new_looks", "new_locations", *(f"new_{c}" for c in CATEGORIES)],
        },
        "scenes": {"type": "array", "items": SCENE, "minItems": 1},
        "panels": {"type": "array", "items": PANEL},
    },
    "required": ["chapter_title", "summary", "bible_update", "scenes", "panels"],
}

SCRIPT_PLAN = {
    "type": "object",
    "properties": {
        "chapter_title": SCRIPT["properties"]["chapter_title"],
        "summary": SCRIPT["properties"]["summary"],
        "bible_update": SCRIPT["properties"]["bible_update"],
        "scenes": SCRIPT["properties"]["scenes"],
        "beats": {"type": "array", "items": _str, "minItems": 4, "maxItems": 4},
    },
    "required": ["chapter_title", "summary", "bible_update", "scenes", "beats"],
}

PANEL_BATCH = {
    "type": "object",
    "properties": {"panels": {"type": "array", "items": PANEL, "minItems": 5, "maxItems": 10}},
    "required": ["panels"],
}
