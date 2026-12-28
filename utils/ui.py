"""CardFlow's shared look: one stylesheet and a few small building blocks every page uses.

Every page starts with `setup_page(...)` instead of its own st.set_page_config + CSS, so
the app reads as one product. Keep page-specific styling out of the pages: add a class
here instead.

Writing guide for labels and help text (what makes the sidebar understandable):
- Label = what it does, in plain words ("Start scanning", not "▶ Start").
- help= says what happens and when you'd change it, in one or two sentences.
- Rarely-changed and risky controls go in an expander ("Advanced", "Danger zone").
- Money in markdown/captions goes through `money()` or `md()`: Streamlit renders text
  between two "$" signs as a math formula, which garbles "$12 against $15".
"""

import html
from typing import Iterable, Optional, Sequence, Tuple

import streamlit as st

from config import settings

# Pill colours, by meaning rather than by page.
PILL_KINDS = ("ok", "info", "warn", "bad", "muted", "accent")

CSS = """
<style>
:root {
  --cf-bg: #0F1117;
  --cf-surface: #181B24;
  --cf-surface-2: #1F2330;
  --cf-border: rgba(255,255,255,0.08);
  --cf-text: #E7E9EE;
  --cf-muted: #9AA0AE;
  --cf-accent: #7C83FD;
  --cf-ok: #3DD68C;
  --cf-info: #5AB0FF;
  --cf-warn: #F5C451;
  --cf-bad: #FF6B6B;
  --cf-radius: 12px;
}

/* Calm the chrome: no rainbow line at the top, tighter top padding. */
[data-testid="stDecoration"] { display: none; }
.block-container { padding-top: 2.2rem; padding-bottom: 4rem; max-width: 1400px; }
html, body, [class*="css"] {
  font-family: "Inter", "Segoe UI", system-ui, -apple-system, sans-serif;
}
h1, h2, h3 { letter-spacing: -0.01em; }
h1 { font-weight: 700; }

/* Bordered containers become soft cards. (The same wrapper also holds unbordered
   blocks, so only the radius and border colour are set here, never a background.) */
div[data-testid="stVerticalBlockBorderWrapper"] {
  border-radius: var(--cf-radius);
  border-color: var(--cf-border) !important;
}

/* Metrics as stat tiles. */
div[data-testid="stMetric"] {
  background: var(--cf-surface);
  border: 1px solid var(--cf-border);
  border-radius: var(--cf-radius);
  padding: 0.7rem 0.9rem;
}
div[data-testid="stMetricLabel"] p {
  color: var(--cf-muted); font-size: 0.74rem; font-weight: 600;
  text-transform: uppercase; letter-spacing: 0.04em;
  white-space: normal; overflow: visible; line-height: 1.25;
}
div[data-testid="stMetricLabel"] > div { overflow: visible; }
div[data-testid="stMetricValue"] { font-size: 1.45rem; font-weight: 700; }
div[data-testid="stMetricValue"] > div { overflow: visible; white-space: nowrap; }

/* Buttons and inputs: rounder, quieter. */
.stButton > button, .stDownloadButton > button, .stLinkButton > a {
  border-radius: 10px; font-weight: 600;
}
div[data-baseweb="input"], div[data-baseweb="select"] > div, textarea {
  border-radius: 10px !important;
}

/* Horizontal radios read as segmented pills (view filters, Buy It Now / Auction). */
div[role="radiogroup"][aria-orientation="horizontal"], .stRadio div[role="radiogroup"] {
  gap: 0.4rem; flex-wrap: wrap;
}
.stRadio div[role="radiogroup"] > label {
  background: var(--cf-surface); border: 1px solid var(--cf-border);
  border-radius: 999px; padding: 0.28rem 0.9rem; margin: 0 !important;
  transition: border-color 0.15s, background 0.15s;
}
.stRadio div[role="radiogroup"] > label:hover { border-color: rgba(124,131,253,0.5); }
.stRadio div[role="radiogroup"] > label:has(input:checked) {
  border-color: var(--cf-accent); background: rgba(124,131,253,0.16);
}
.stRadio div[role="radiogroup"] > label > div:first-child { display: none; }
.stRadio div[role="radiogroup"] > label p { font-size: 0.88rem; font-weight: 600; }

/* Sidebar: grouped, with small section labels. */
section[data-testid="stSidebar"] { border-right: 1px solid var(--cf-border); }
section[data-testid="stSidebar"] .block-container { padding-top: 1rem; }
.cf-side-label {
  color: var(--cf-muted); font-size: 0.72rem; font-weight: 700;
  text-transform: uppercase; letter-spacing: 0.08em;
  margin: 1.1rem 0 0.35rem 0;
}

/* Stat tiles (ui.stats): a grid that wraps instead of truncating labels. */
.cf-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(118px, 1fr));
            gap: 0.6rem; margin: 0.2rem 0 1rem 0; }
.cf-stat { background: var(--cf-surface); border: 1px solid var(--cf-border);
           border-radius: var(--cf-radius); padding: 0.65rem 0.85rem; }
.cf-stat-label { color: var(--cf-muted); font-size: 0.7rem; font-weight: 700;
                 text-transform: uppercase; letter-spacing: 0.05em; line-height: 1.3; }
.cf-stat-value { font-size: 1.4rem; font-weight: 700; margin-top: 0.15rem;
                 font-variant-numeric: tabular-nums; white-space: nowrap; }
.cf-stat[title] { cursor: help; }

/* Page header. */
.cf-header { display: flex; align-items: center; gap: 0.75rem; margin-bottom: 0.15rem; }
.cf-header h1 { margin: 0; padding: 0; font-size: 1.9rem; }
.cf-sub { color: var(--cf-muted); font-size: 0.95rem; margin-bottom: 1.2rem; }

/* Pills. */
.cf-pill {
  display: inline-block; padding: 2px 10px; border-radius: 999px;
  font-size: 0.72rem; font-weight: 700; letter-spacing: 0.03em; line-height: 1.6;
  white-space: nowrap; vertical-align: middle;
}
.cf-pill.ok     { background: rgba(61,214,140,0.14);  color: var(--cf-ok); }
.cf-pill.info   { background: rgba(90,176,255,0.14);  color: var(--cf-info); }
.cf-pill.warn   { background: rgba(245,196,81,0.15);  color: var(--cf-warn); }
.cf-pill.bad    { background: rgba(255,107,107,0.15); color: var(--cf-bad); }
.cf-pill.muted  { background: rgba(255,255,255,0.07); color: var(--cf-muted); }
.cf-pill.accent { background: rgba(124,131,253,0.16); color: var(--cf-accent); }

/* Compact list rows (published cards, result lists). */
.cf-row {
  display: flex; align-items: center; gap: 0.6rem; padding: 0.45rem 0.2rem;
  border-bottom: 1px solid var(--cf-border); font-size: 0.9rem;
}
.cf-row .cf-grow { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis;
                   white-space: nowrap; }
.cf-row .cf-num  { font-variant-numeric: tabular-nums; font-weight: 600; }
.cf-row a { color: var(--cf-accent); text-decoration: none; }

/* Empty state. */
.cf-empty {
  text-align: center; padding: 2.5rem 1rem; color: var(--cf-muted);
  border: 1px dashed var(--cf-border); border-radius: var(--cf-radius);
}
.cf-empty b { color: var(--cf-text); display: block; font-size: 1.05rem;
              margin-bottom: 0.3rem; }

.cf-muted { color: var(--cf-muted); }
.block-container a:not([data-testid]) { color: var(--cf-accent); }
</style>
"""


def setup_page(title: str, icon: str = "🃏", subtitle: str = "",
               status: Optional[Tuple[str, str]] = None, show_header: bool = True) -> None:
    """Page config, shared styles and the page header. Call first on every page.

    status = (text, pill kind) shown next to the title, e.g. ("Scanning", "ok").
    """
    st.set_page_config(page_title="CardFlow · " + title if title != "CardFlow" else title,
                       page_icon=icon, layout="wide")
    st.markdown(CSS, unsafe_allow_html=True)
    if show_header:
        header(title, subtitle, status)


def header(title: str, subtitle: str = "", status: Optional[Tuple[str, str]] = None) -> None:
    """Title row. Uses st.title so tests and screen readers still see a real heading."""
    if status:
        cols = st.columns([6, 1])
        with cols[0]:
            st.title(title)
        cols[1].markdown('<div style="text-align:right;padding-top:1.1rem">{}</div>'.format(
            pill(*status)), unsafe_allow_html=True)
    else:
        st.title(title)
    if subtitle:
        st.markdown('<div class="cf-sub">{}</div>'.format(md(subtitle)), unsafe_allow_html=True)


def pill(text: str, kind: str = "muted") -> str:
    """Inline HTML for a small coloured label. kind: ok, info, warn, bad, muted, accent."""
    kind = kind if kind in PILL_KINDS else "muted"
    return '<span class="cf-pill {}">{}</span>'.format(kind, html.escape(str(text)))


def pills(items: Iterable[Tuple[str, str]]) -> str:
    return " ".join(pill(text, kind) for text, kind in items)


def side_label(text: str) -> None:
    """A small uppercase section label for the sidebar (lighter than st.header)."""
    st.markdown('<div class="cf-side-label">{}</div>'.format(html.escape(text)),
                unsafe_allow_html=True)


def md(text) -> str:
    """Text made safe for st.markdown/st.caption: "$" no longer starts a math formula."""
    return str(text if text is not None else "").replace("$", "\\$")


def money(value, cents: bool = True) -> str:
    """$12.50 for markdown/captions (escaped). Blank for None."""
    if value is None or value == "":
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return md(value)
    return ("\\${:,.2f}" if cents else "\\${:,.0f}").format(number)


def stats(items: Sequence[Tuple[str, object]], helps: Optional[Sequence[str]] = None) -> None:
    """A row of stat tiles that wraps on narrow screens. items = [(label, value)];
    keep labels to one or two words. helps = hover text per tile."""
    tiles = []
    for index, (label, value) in enumerate(items):
        tip = helps[index] if helps and index < len(helps) and helps[index] else ""
        tiles.append('<div class="cf-stat"{}><div class="cf-stat-label">{}</div>'
                     '<div class="cf-stat-value">{}</div></div>'.format(
                         ' title="{}"'.format(html.escape(tip, quote=True)) if tip else "",
                         html.escape(str(label)), html.escape(str(value))))
    # &#36; instead of "$": two dollar signs anywhere in the grid would pair up as math.
    st.markdown('<div class="cf-stats">{}</div>'.format("".join(tiles)).replace("$", "&#36;"),
                unsafe_allow_html=True)


def empty_state(title: str, body: str = "") -> None:
    st.markdown('<div class="cf-empty"><b>{}</b>{}</div>'.format(
        html.escape(title), md(body)), unsafe_allow_html=True)


def row(cells: Sequence[str]) -> str:
    """HTML for one compact list row. Wrap the stretchy cell in <span class="cf-grow">."""
    return '<div class="cf-row">{}</div>'.format("".join(cells))


def paid_search_picker(listings, key: str, cooldown_days: float = 0) -> set:
    """Choose which live listings may use paid sold searches. None, unless changed.

    Returns the listing keys to hand to suggest_for_listings(paid_keys=...).
    """
    from core.reprice import pick_paid_searches

    picks = {"none": {"keys": set(), "searches": 0},
             "dear": pick_paid_searches(listings, 50, cooldown_days),
             "all": pick_paid_searches(listings, 0, cooldown_days)}
    names = {"none": "None (free)", "dear": "Cards $50 and up",
             "all": "Every listing"}

    def label(choice):
        count = picks[choice]["searches"]
        if choice == "none":
            return names[choice]
        return "{} ({} search{})".format(names[choice], count, "" if count == 1 else "es")

    choice = st.selectbox(
        "Paid sold searches", list(names), format_func=label, key=key,
        help="Your monthly searches are best spent on new cards. For free, each listing is "
             "priced from sales saved in the last {} days, or from live asking prices, "
             "which never justify a raise. Cards searched in the last week cost nothing "
             "to include.".format(settings.SAVED_SALES_MAX_AGE_DAYS))
    return picks[choice]["keys"]
