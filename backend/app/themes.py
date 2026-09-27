"""Art themes chosen per series: a look borrowed from an existing webtoon.

A theme steers the text model (bible and script prompts) and adds fixed tags to the pictures
drawn in the story's world: panels and location sheets. Character and entry sheets keep their
plain white background, because they are used as references.
"""

from dataclasses import dataclass, field

DEFAULT = "default"


@dataclass(frozen=True)
class Theme:
    name: str
    description: str
    bible: str = ""  # added to the bible prompt
    script: str = ""  # added to the script prompt
    positive: str = ""  # every panel and location sheet
    negative: str = ""
    # Per shot: what the background turns into. Shots not listed keep their location.
    backdrop: dict[str, str] = field(default_factory=dict)
    # Per shot: how much of the location sheet and its tags still shows behind the backdrop.
    set_weight: dict[str, float] = field(default_factory=dict)


THEMES = {
    DEFAULT: Theme(
        name="Default",
        description="The style is chosen from the novel's description.",
    ),
    "exiled_heavy_knight": Theme(
        name="Exiled Heavy Knight (dark)",
        description="Like the webtoon of 'The Exiled Heavy Knight Knows How to Game the System': crisp "
                    "full-color manhwa art, characters lit against dark, near-black backgrounds, "
                    "strong rim light, deep shadows and glowing effects.",
        bible=(
            "\nArt theme: the series is drawn like the webtoon 'The Exiled Heavy Knight Knows How to Game "
            "the System': crisp, clean full-color Korean webtoon art with sharp line work, glossy cel "
            "shading and saturated highlights, set against dark backgrounds. The dark backgrounds, "
            "rim light and high contrast are added to every panel for you; style.positive_prefix stays "
            "quality, medium and rendering tags only. style.palette: deep blacks, charcoal and navy "
            "shadows, with vivid accent colors from light sources, magic and game windows. Location "
            "lightings favour dramatic, directional light (torchlight, moonlight, a single window) over "
            "flat daylight.\n"
        ),
        script=(
            "\nArt theme: dark-background webtoon. Emotional beats, inner monologue, reveals and "
            "reactions work best as close-ups (they are drawn in front of a dark backdrop). Use "
            "establishing and wide shots when the place matters. Effects (sword trails, magic, system "
            "windows) glow against the dark: name the glow in art_prompt.\n"
        ),
        positive="high contrast, dramatic lighting, rim lighting, deep shadows, cinematic lighting, vivid colors",
        negative="pastel colors, washed out, faded, low contrast, flat lighting, overexposed, white background",
        backdrop={
            "close-up": "dark background, black background, gradient background, glowing particles",
            "extreme close-up": "dark background, black background, gradient background",
            "medium": "dark background, vignetting",
            "over-the-shoulder": "dark background, vignetting",
            "action": "dark background, motion blur, glowing",
        },
        set_weight={"close-up": 0.0, "extreme close-up": 0.0, "medium": 0.08,
                    "over-the-shoulder": 0.08, "action": 0.08},
    ),
}


def get(theme_id: str | None) -> Theme:
    return THEMES.get(theme_id or DEFAULT, THEMES[DEFAULT])
