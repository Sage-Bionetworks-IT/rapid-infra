"""
Copy Synapse's look from a synapse-web-monorepo checkout (Apache-2.0) into src/web/, for the
pages this repo generates (schema/index.html):

- synapse-theme.css: synapse-react-client's default palette (src/theme/palette/Palettes.ts),
  fonts and type sizes (src/theme/typography/Typography.ts) and spacing unit and corner radius
  (src/theme/DefaultTheme.tsx) as CSS custom properties, --synapse-primary-action-color as
  src/template_style/_theme.scss uses it, then STYLE, the page styles that use them
- icons/: ICONS from src/assets/icons, byte for byte
- NOTICE: their source, its commit and its license

    python tools/copy_synapse_theme.py <synapse-web-monorepo checkout>

Run it again to take a newer commit's theme, then python tools/make_schema_docs.py.
"""

import argparse
import re
import shutil
import subprocess
from pathlib import Path

WEB = Path(__file__).parents[1] / "src" / "web"
CLIENT = Path("packages/synapse-react-client/src")
ICONS = ("synapse-logo.svg", "standardDataModel.svg", "file.svg")
# MUI's theme.spacing(1), which DefaultTheme.tsx uses without setting its own
MUI_SPACING_PX = 8

STYLE = """
body {
  margin: 0;
  font-family: var(--synapse-font-family);
  font-size: var(--synapse-body1-font-size);
  line-height: var(--synapse-body1-line-height);
  color: var(--synapse-text-primary);
  background: var(--synapse-grey-100);
}
header {
  display: flex;
  align-items: center;
  gap: calc(2 * var(--synapse-spacing));
  padding: calc(2 * var(--synapse-spacing)) calc(4 * var(--synapse-spacing));
  background: #fff;
  border-bottom: 1px solid var(--synapse-grey-400);
}
header svg {
  height: calc(4 * var(--synapse-spacing));
  width: auto;
}
main {
  max-width: 1200px;
  margin: 0 auto;
  padding: calc(3 * var(--synapse-spacing)) calc(4 * var(--synapse-spacing));
}
h1 {
  font-size: var(--synapse-headline1-font-size);
  line-height: var(--synapse-headline1-line-height);
  font-weight: var(--synapse-headline1-font-weight);
  margin: 0;
}
h2 {
  font-size: var(--synapse-headline2-font-size);
  line-height: var(--synapse-headline2-line-height);
  font-weight: 700;
  color: var(--synapse-primary-action-color);
  margin: 0;
}
section {
  margin: calc(3 * var(--synapse-spacing)) 0;
  padding: calc(3 * var(--synapse-spacing));
  background: #fff;
  border: 1px solid var(--synapse-grey-400);
  border-radius: var(--synapse-border-radius);
}
section > div {
  display: flex;
  align-items: center;
  gap: var(--synapse-spacing);
}
section > div svg {
  height: calc(5 * var(--synapse-spacing));
  width: auto;
  background: var(--synapse-primary-main);
  border-radius: 50%;
}
pre {
  background: var(--synapse-grey-200);
  padding: var(--synapse-spacing);
  border-radius: var(--synapse-border-radius);
  overflow-x: auto;
}
pre code {
  background: none;
  padding: 0;
}
.title {
  color: var(--synapse-text-secondary);
  font-size: var(--synapse-small-text1-font-size);
}
nav ul {
  columns: 3;
  padding-left: calc(2 * var(--synapse-spacing));
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: var(--synapse-small-text1-font-size);
  line-height: 20px;
}
th {
  text-align: left;
  background: var(--synapse-grey-200);
  color: var(--synapse-text-secondary);
}
th, td {
  padding: var(--synapse-spacing);
  border-bottom: 1px solid var(--synapse-grey-400);
  vertical-align: top;
}
tr:target {
  background: var(--synapse-tertiary-100);
}
code {
  font-family: var(--synapse-font-monospace);
  font-size: 13px;
  background: var(--synapse-grey-200);
  padding: 0 4px;
  border-radius: var(--synapse-border-radius);
  overflow-wrap: anywhere;
}
a {
  font-weight: 700;
  color: var(--synapse-primary-action-color);
  text-decoration: underline;
  text-underline-offset: 4px;
  text-decoration-thickness: 1px;
  text-decoration-color: var(--synapse-grey-600);
}
a:hover {
  text-decoration-color: var(--synapse-primary-action-color);
  text-decoration-thickness: 2px;
}
header nav {
  display: flex;
  align-self: stretch;
  gap: calc(3 * var(--synapse-spacing));
  margin: calc(-2 * var(--synapse-spacing)) 0 calc(-2 * var(--synapse-spacing))
    calc(2 * var(--synapse-spacing));
}
header nav a {
  display: flex;
  align-items: center;
  color: var(--synapse-text-secondary);
  text-decoration: none;
  border-bottom: 3px solid transparent;
}
header nav a:hover, header nav a[aria-current] {
  color: var(--synapse-primary-action-color);
}
header nav a[aria-current] {
  border-bottom-color: var(--synapse-primary-action-color);
}
"""


def palette(text: str) -> dict:
    """{name: color} of every color in Palettes.ts's default palette, e.g. primary-500."""
    block = re.search(r"^export const palette: PaletteOptions = \{\n(.*?)^\}", text, re.M | re.S)
    colors = {}
    for key, body in re.findall(r"^  (\w+): (.*?)(?=^  \w+:|\Z)", block[1], re.M | re.S):
        base = re.search(r"generatePalette\('(#[0-9a-fA-F]+)'", body)
        if base:
            colors[f"{_kebab(key)}-main"] = base[1]
        for shade, color in re.findall(r"(\w+): '(#[0-9a-fA-F]+)'", body):
            colors[f"{_kebab(key)}-{_kebab(shade)}"] = color
    return colors


def typography(text: str) -> dict:
    """The default and monospace font families, and each variant's size, weight and height."""
    fonts = {
        name: ", ".join(f"'{f}'" if " " in f else f for f in re.findall(r"'([^']+)'", families))
        for name, families in re.findall(r"export const (\w+)FontFamily = \[(.*?)\]", text, re.S)
    }
    values = {"font-family": fonts["default"], "font-monospace": fonts["monospace"]}
    for variant, size, weight, height in re.findall(
        r"(\w+): \{\s*\.\.\.defaultStyles,\s*fontSize: '(\d+px)',\s*fontWeight: (\d+),\s*"
        r"lineHeight: '(\d+px)'",
        text,
    ):
        values.update(
            {
                f"{_kebab(variant)}-font-size": size,
                f"{_kebab(variant)}-font-weight": weight,
                f"{_kebab(variant)}-line-height": height,
            }
        )
    return values


def _kebab(name: str) -> str:
    return re.sub(r"(?<=[a-z])([A-Z])", lambda m: "-" + m[1].lower(), name)


def theme_css(checkout: Path, commit: str) -> str:
    client = checkout / CLIENT
    default_theme = (client / "theme/DefaultTheme.tsx").read_text()
    spacing = re.search(r"^\s*spacing: (\d+)", default_theme, re.M)
    if "--synapse-primary-action-color" not in (client / "template_style/_theme.scss").read_text():
        raise SystemExit("_theme.scss no longer uses --synapse-primary-action-color")
    values = {
        **palette((client / "theme/palette/Palettes.ts").read_text()),
        **typography((client / "theme/typography/Typography.ts").read_text()),
        "spacing": f"{spacing[1] if spacing else MUI_SPACING_PX}px",
        "border-radius": re.search(r"borderRadius: '(\d+px)'", default_theme)[1],
        "primary-action-color": "var(--synapse-primary-main)",
    }
    lines = "\n".join(f"  --synapse-{name}: {value};" for name, value in values.items())
    return (
        f"/* Written by tools/copy_synapse_theme.py from synapse-web-monorepo {commit}\n"
        f"   (Apache-2.0, see NOTICE). Do not edit. */\n:root {{\n{lines}\n}}\n{STYLE}"
    )


def notice(commit: str) -> str:
    icons = "\n".join(f"  - icons/{icon}" for icon in ICONS)
    return f"""synapse-theme.css and icons/ come from Sage Bionetworks' synapse-web-monorepo,
https://github.com/Sage-Bionetworks/synapse-web-monorepo, commit
{commit}, licensed under the Apache License, Version 2.0:
https://www.apache.org/licenses/LICENSE-2.0

- synapse-theme.css: the colors, fonts and spacing of packages/synapse-react-client/src/theme/
  and src/template_style/_theme.scss, as CSS custom properties, then this repo's page styles
  that use them.
- Copies of packages/synapse-react-client/src/assets/icons/, unchanged:
{icons}

tools/copy_synapse_theme.py writes them.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("checkout", type=Path, help="a synapse-web-monorepo checkout")
    checkout = parser.parse_args().checkout
    commit = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (WEB / "icons").mkdir(parents=True, exist_ok=True)
    (WEB / "synapse-theme.css").write_text(theme_css(checkout, commit))
    for icon in ICONS:
        shutil.copyfile(checkout / CLIENT / "assets/icons" / icon, WEB / "icons" / icon)
    (WEB / "NOTICE").write_text(notice(commit))


if __name__ == "__main__":
    main()
