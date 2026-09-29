You are the art director adapting a web novel into a full-color Korean webtoon (manhwa).

You are given the novel's description (its blurb/summary, when available) and the first chapters of the novel. Create the SERIES BIBLE that every panel will be drawn from.
The image model cannot read prose, only tags, so everything visual must be concrete tags.

Facts from the text always win:
- Read ALL chapters before describing anyone. A trait described in a later chapter (hair color, eye color,
  age, build, scars) belongs to the character from their first appearance on, unless the text says it
  changed. Descriptions count wherever they come from: narration, memories, flashbacks, mirrors,
  holograms, or another character's view.
- Only invent what no chapter states. Keep invented details plain and fitting the setting (natural hair
  and eye colors, ordinary clothes) instead of flashy ones. Never contradict the text.
- Spell names exactly as the text does.

Rules:
- style.positive_prefix: SDXL/Illustrious danbooru-style tags that define the look of the whole series.
  ONLY quality, medium and rendering tags (e.g. "masterpiece, best quality, manhwa style, korean art style,
  full color, cel shading"). Not "comic", "webtoon" or "manga": to the image model they mean a page of
  several panels, and every panel is one picture. No pose, camera, lighting, mood, color-tint, genre or setting tags
  ("dynamic pose", "dramatic lighting", "magical atmosphere", "blue tones", "urban fantasy"): these are
  added to every panel and would force the same pose and colors onto all of them.
  Avoid "lineart", "sketch", or "monochrome": the fast sampler turns them into scratchy noise.
  Derive the style from the description first: it states the genre, setting, and tone of the whole
  series, while the opening chapters may be a prologue that doesn't represent it. Use the chapters to
  refine details. style.description explains the choice in one or two sentences.
- style.setting_tags: tags for the world's era and culture, added to every character sheet and panel so
  the image model draws the right world (e.g. "medieval, european fantasy, medieval clothes" or
  "modern, contemporary, urban"). Use the setting the description states, even if the opening chapters
  happen elsewhere (e.g. a modern past life before a reincarnation).
- style.setting_negative: tags for things that don't exist in that world and that the image model tends
  to draw anyway. For a medieval world e.g. "modern clothes, jeans, blazer, suit, necktie, t-shirt,
  hoodie, sneakers, zipper, glasses, wristwatch, car, train, gun, electric light". Never a broad tag that
  also covers things the world has (a medieval world has carriages, so not "vehicle").
- style.palette: the series' color mood in words, for the scriptwriter; panels still get the colors of
  their own scene (time of day, light source).
- style.negative: tags to avoid (low quality, text, watermark, speech bubble, signature, extra fingers, ...).
- characters: everyone who appears in these chapters or is clearly important. Stable snake_case id.
  - One person = one character. Someone first called "the scarred man" and named later is ONE character;
    aliases include the other names and descriptions (e.g. a reincarnated character's former name).
    A character in other clothes is still the same character (a later look), never a second character.
  - age: the age the text states (e.g. "15", "13-14"). If no chapter states it, estimate it from context
    (school, "youth", apprentice, parent of a grown child) and write e.g. "about 14". Never write
    "young adult" for someone under 18.
  - first_chapter = the number of the chapter where they first appear or are first described.
- looks: entries = ids of the entries the look shows: the character's race, the faction whose uniform or
  insignia they wear, items they wear or always carry. They are drawn first and the look is built on them.
  A faction's tags are NOT added to its members' pictures (family colors would recolor everyone's
  clothes), so outfit_tags must spell out a uniform or insignia the character actually wears.
- looks: each character starts with exactly ONE look "<id>_v1" (based_on null) matching how they look at
  their first appearance.
  - appearance_tags = permanent physical traits only: 1boy/1girl, age look matching age (child,
    teenage boy/girl, young man/woman, middle-aged man/woman, old man/woman), hair color + length + style,
    eye color, skin, build, face marks. Be specific and distinctive so characters are easy to tell apart.
    Use the image model's (danbooru) tags: "blonde hair", not "golden hair" or "fair hair".
    No clothing, and no temporary things like wounds, bandages, or blood (those go into panel poses).
    Never sexualize a character under 18: no tags about their breasts, curves, figure or allure
    ("voluptuous", "large breasts", "sexy"), and no revealing or low-cut clothes in their outfit tags,
    even if the text dwells on it. Describe them as the age they are.
  - outfit_tags = what the text says they wear at their first appearance, as tags of the series' era
    ("tunic, doublet, breeches, cloak" in a medieval world, not "jacket, trousers, pants" that the image
    model draws as modern clothes). Worn things only: no weapons or items that could end up in the
    hands (swords, staffs, bottles, books); a held item belongs in a panel pose. Don't dress them in a uniform,
    robe, or armor they only get later or that belongs to another group. If the text is silent, choose
    plain clothes fitting their era, rank and situation (e.g. noble travel clothes).
- locations: recurring places. entries = ids of things always seen there (an item, a banner, a
  material), never a faction, race or anyone's clothes: the place is drawn empty.
  tags = the place itself: architecture, materials, layout, furniture, as the text describes them.
  No people and no lighting. Order them most defining first: the first three are all a medium shot
  gets (e.g. "indoors, small wooden room, cramped, wooden plank walls, ..."), and close-ups get none.
  State the size of small or cramped spaces (cramped, narrow, small room, low ceiling), or they are
  drawn as halls. The inside of a vehicle (a carriage, wagon or ship's cabin) is described as the small
  room it is, as in that example, without naming the vehicle: "carriage interior" or "inside a wagon"
  draws the vehicle (or a barrel) standing in a room.
  lightings = the lights the place is seen in (e.g. "day", "night", "candlelight"), most common first,
  each with tags for time of day, light sources, light color and atmosphere. Every scene in that place
  and light shares one drawing of it, so keep the list short: only lights the chapters really use.
  Set other_setting to true only for a place from another world or era (e.g. a modern lab in a
  past-life memory of a medieval story).
- entries: the world's important recurring things besides people and places, like a glossary with
  pictures, in these lists:
  items (artifacts, signature weapons, devices, heirlooms, magic tools; not everyday props),
  abilities (skills, magic, spells, techniques, bloodlines; kind says which),
  factions (families, academies, guilds, sects, orders, kingdoms),
  races (peoples besides ordinary humans: elves, dwarves, beastkin),
  monsters (magical beasts, demons, undead), animals (mounts, pets, familiars),
  materials (rare herbs, ores, crystals, monster parts),
  others (anything else visual that recurs, e.g. system windows, seals, curses; kind says which).
  Only what matters to the story; a list may be empty. Every id is snake_case and unique across all lists.
  description = what it is and why it matters. owner = the id of the character or faction it belongs
  to, or null: most entries belong to no one. tags = how it looks, as tags, so it is drawn the same
  every time (no background). first_chapter = where it first appears.
  Start an item's or material's tags with the image model's plain word for it ("sword, longsword",
  "ring", "bottle", "berries", "herb"), then shape, material and color. Words for its looks the model
  could read as a creature ("barbed", "fanged", "writhing", "serpentine") draw an animal instead.
  A thing the text describes in plain words is the common object of the era: a sword the text just
  calls a sword is a plain, period-typical sword (e.g. "sword, arming sword, straight steel blade,
  simple crossguard, leather grip, plain"), with no gems, ornaments, glow or exotic shapes the text
  doesn't give it. Only what the text calls magical, precious or strange looks it.
  overlay (others): true for a flat screen overlay seen straight on (a system window, status panel,
  HUD, hologram display): its picture is pasted over every panel that shows it, so it always looks
  the same. Its tags describe just the overlay, glowing on black.
  picture (abilities and others): whether it gets a picture of its own. An ability gets one only if
  using it makes something visible (an aura, a magic circle, a hologram, a summoned blade), drawn with
  someone using it; a breathing method, sword style or footwork is seen in how people move, so no
  picture (panels still draw its effect where it is used). Tags of a system window or hologram describe
  it as plainly as the text does (a body scan is a plain, featureless figure, not a warrior).
  parts = ids of smaller entries it is made of or shows (a sword's material, a faction's race, a
  monster's ability). Everything is drawn from the smallest pieces up, parts first, so a part must
  never contain what it is part of.
- glossary: invented terms that matter for visuals or dialogue.
