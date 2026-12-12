"""
SPX scanner viewer -- Streamlit Cloud front end.

Data flow: the scanner (running on the home PC) writes its dashboard state to
a JSON file inside a Google Drive-synced folder every cycle. Drive's own sync
uploads it. This app reads that file and renders it using the *same* chart
code as the local dashboard (dashboard_template.html is a copy of
dashboard.html with its fetch('/state') polling loop swapped for an
applyState() entry point) -- no chart logic is duplicated or reimplemented.

HOW THE REFRESH WORKS (and why it is not the obvious thing)

The obvious thing -- st_autorefresh rerunning the whole script every 15s --
is what this app used to do, and it made the page hard to actually read: a
rerun rebuilds the component's iframe from scratch, so every 15 seconds the
document being read was destroyed and replaced. Scroll position, the ticker
that was open, expanded alert rows: all gone. That is a known Streamlit
limitation with no official fix (streamlit/streamlit#9002 and years of forum
threads); an embedded page cannot opt out of being re-rendered.

So the dashboard is no longer re-rendered at all. It is drawn ONCE, and a
separate, invisible fragment does the refreshing:

    dashboard iframe  (height 2400, rendered once, never touched again)
    feed iframe       (1px, inside @st.fragment(run_every=15))

A fragment rerun re-executes ONLY that fragment and leaves the rest of the
page untouched -- that is what fragments are for. So every 15s just the tiny
feed is rebuilt. Its script reaches into the dashboard's iframe (same origin,
so this is allowed) and calls applyState(newData), which updates the numbers
in place without rebuilding anything.

The page therefore behaves like a real scanner: it stays put and the numbers
move. Ticker selection is handled by the page's own ticker bar again, not by
a Streamlit radio, because the page's own JS state now survives -- which is
also why the radio and its CSS reskin are gone.

Why not let the browser fetch the JSON itself, and skip Python? Google does
not allow it. Tested 2026-09-22 from a browser: drive.google.com/uc and
drive.usercontent.google.com both fail CORS outright, and the Drive v3 API
answers 403 without an API key -- which would mean a Google credential
sitting in public page source. Fetching server-side has none of those
problems.

TWO PAGES, ONE APP (2026-12-11)

The default page is walldesk -- the WHOLE desk, every tab, generated from
walldesk/app/index.html by walldesk/viewer/make_desk_template.py. Not a
selection and not a rewrite: the same page, so it cannot show different
numbers from the one on the home PC.

The old dashboard is still here, unchanged, at ?view=old. Its template and
its state.json feed are untouched, so it stays the one-click fallback.

HOW THE DESK IS FED, AND WHY IT IS TWO FILES

The desk is ~2.6 MB, mostly the per-cycle gamma grids and VOI that make the
replay slider work. That is fine to send once and absurd to send every 72
seconds -- re-pushing it on a timer would be ~135 MB an hour down to the
reader's browser. So walldesk publishes two files:

    walldesk_desk.json   the whole desk, rewritten every ~6 minutes
    walldesk_live.json   ~16 KB -- the latest cycle, the tail of the bars
                         and that cycle's expected-move quotes

This app fetches the big one ONCE, renders the page, and then the feed
fragment pushes only the small one, which the page merges with its own
applyLive(). So the chart, chips, tiles, expected move, OI walls, gauges and
caption all move; the heavy tabs (whale prints, heat map, gamma grid, VOI,
the alerts feed, the bot desk) are current as of the last full load and
refresh when the page is reloaded.

Each page has its own Drive file and therefore its own secret. If
WALLDESK_DESK_URL is not set, the app falls back to the old page and says
why, so a half-finished setup shows the working screen rather than an error.

Secrets required (this app's Settings -> Secrets on Streamlit Cloud):
    DRIVE_STATE_URL    = "https://drive.google.com/uc?export=download&id=<FILE_ID>"
    WALLDESK_DESK_URL  = "https://drive.google.com/uc?export=download&id=<FILE_ID>"
    WALLDESK_LIVE_URL  = "https://drive.google.com/uc?export=download&id=<FILE_ID>"

The second and third <FILE_ID> come from the Drive share links for
walldesk_desk.json and walldesk_live.json, the same way the first one did.

<FILE_ID> comes from the Drive share link for state.json once the scanner has
created it (Share -> Anyone with the link -> Viewer -> copy link -- the ID is
the long string between "/d/" and "/view" in that link). A plain filesystem
path also works, which is handy for running this viewer on the home PC
straight against the synced folder.
"""

import json
import os

import requests
import streamlit as st

st.set_page_config(page_title="SPX Scanner", layout="wide")

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(HERE, "dashboard_template.html")
DESK_TEMPLATE_PATH = os.path.join(HERE, "desk_template.html")
REFRESH_SECONDS = 15
DASHBOARD_HEIGHT = 2400        # initial only; the page resizes its own frame
DESK_HEIGHT = 3000             # ditto; the desk's Market tab is taller


def _secret(name: str) -> str | None:
    try:
        v = st.secrets.get(name)
    except Exception:                                     # noqa: BLE001
        v = None                                          # no secrets.toml at all
    return v or os.environ.get(name)


def _source() -> str | None:
    return _secret("DRIVE_STATE_URL")


def _load(src: str) -> dict:
    """The scanner's state, from Drive over HTTP or from a local path."""
    if src.lower().startswith(("http://", "https://")):
        resp = requests.get(src, timeout=10)
        resp.raise_for_status()
        return resp.json()
    with open(src, encoding="utf-8") as fh:
        return json.load(fh)


def _js_payload(data: dict) -> str:
    # JSON is valid JS, except a literal "</script>" inside a string would
    # close the tag early -- escape it before inlining.
    return json.dumps(data).replace("</", "<\\/")


# ---- which page ------------------------------------------------------------
# ?view=old pins the previous dashboard. Anything else is the walldesk phone
# page, unless its own secret is missing -- in which case fall back rather
# than show an error, because the old page still works perfectly.
WANT_OLD = st.query_params.get("view") == "old"
DESK_URL = _secret("WALLDESK_DESK_URL")
LIVE_URL = _secret("WALLDESK_LIVE_URL") or DESK_URL
USE_DESK = (not WANT_OLD) and bool(DESK_URL) and os.path.isfile(DESK_TEMPLATE_PATH)
FELL_BACK = (not WANT_OLD) and not USE_DESK

# The full desk is fetched once for the initial render; the feed fragment
# below polls the small file instead.
src = DESK_URL if USE_DESK else _source()
if not src:
    st.error("DRIVE_STATE_URL isn't set yet. Add it under this app's Settings -> Secrets.")
    st.stop()

try:
    first = _load(src)
except Exception as e:                                    # noqa: BLE001
    st.warning(f"Couldn't load live data yet ({type(e).__name__}: {e}). "
               "Waiting for the scanner to publish -- this is expected before it's running.")
    st.stop()

# Streamlit's own chrome fights this page on a phone: the header sits ABSOLUTE
# over the top ~60px, so the dashboard's first row of tickers ended up hidden
# behind it, and the default container padding wastes width that a 375px
# screen does not have. The dashboard is the whole app here, so the chrome
# goes. (Reported 2026-09-22: "the top of the page is cut off, I can't see
# SPX QQQ or USO".)
st.markdown("""<style>
  header[data-testid="stHeader"], [data-testid="stToolbar"]{display:none !important}
  .stMain .block-container{padding:0 !important;max-width:100% !important}
  .stMain iframe[height="1"]{display:block;height:1px !important;border:0}
  .stAppDeployButton, [data-testid="stDecoration"]{display:none !important}
</style>""", unsafe_allow_html=True)

if FELL_BACK:
    st.caption("Showing the previous dashboard: WALLDESK_DESK_URL isn't set "
               "yet (or desk_template.html is missing).")

# ---- the dashboard itself: drawn once, then never re-rendered --------------
with open(DESK_TEMPLATE_PATH if USE_DESK else TEMPLATE_PATH,
          encoding="utf-8") as fh:
    template = fh.read()
# DASHBOARD_HEIGHT is only the starting size. The page measures its own
# content and resizes this frame from the inside (fitFrame() in the template),
# so there is no inner scrollbar and the phone scrolls the page itself --
# one scroller, not two nested ones.
st.iframe(template.replace("__PAYLOAD__", _js_payload(first)),
          height=DESK_HEIGHT if USE_DESK else DASHBOARD_HEIGHT)


# ---- the feed: the only thing that reruns ---------------------------------
@st.fragment(run_every=REFRESH_SECONDS)
def _feed():
    """Push fresh state into the dashboard iframe without rebuilding it.

    Rendered 1px tall -- there is nothing to look at. On a fragment rerun
    only this iframe is replaced, so its <script> runs again with new data
    while the dashboard's document, and everything the reader was doing in
    it, stays exactly as it was.
    """
    # The desk is fed the SMALL file here, never the 2.6 MB one: the big
    # one was already sent with the initial render and nothing in it changes
    # minute to minute except the current cycle, which is what this carries.
    try:
        data = _load(LIVE_URL if USE_DESK else src)
    except Exception as e:                                # noqa: BLE001
        # A failed poll is not worth tearing the page down for: the page
        # keeps showing the last good state and marks itself stale on its own.
        st.iframe(f"<script>console.warn('viewer: feed fetch failed: "
                  f"{type(e).__name__}');</script>", height=1)
        return

    st.iframe(f"""<script>
// Hand the new state to the dashboard. st.iframe embeds HTML same-origin
// with the app page (its own docs say so), so this reach-across is allowed.
// The dashboard is identified by the function it exposes rather than by
// position, because Streamlit decides the DOM order, not us.
(function(){{
  const payload = {_js_payload(data)};
  let tries = 0;
  (function push(){{
    try{{
      for(const f of window.parent.document.querySelectorAll('iframe')){{
        const w = f.contentWindow;
        if(!w) continue;
        // The desk merges a delta with applyLive(); the old dashboard takes
        // a whole state with applyState(). Whichever the page exposes.
        if(typeof w.applyLive === 'function'){{ w.applyLive(payload); return; }}
        if(typeof w.applyState === 'function'){{ w.applyState(payload); return; }}
      }}
    }}catch(e){{ /* dashboard not up yet */ }}
    if(++tries < 40) setTimeout(push, 250);        // ~10s of grace on first load
  }})();
}})();
</script>""", height=1)


_feed()


# ---- the Pine script, with a copy button ----------------------------------
@st.fragment
def _pine():
    """Show the TradingView overlay the scanner builds each cycle.

    Deliberately NOT on a timer. This is a copy-and-paste target, and an
    expander that re-renders on its own schedule would collapse or shift under
    the cursor mid-copy. It refreshes when the button is pressed -- and being
    a fragment, that button reruns only this block, so the dashboard iframe
    above is untouched.

    st.code supplies the copy button itself.
    """
    # Only the old dashboard's state.json carries a Pine overlay. Return
    # BEFORE the fetch on the desk: src is the 2.6 MB desk file there, and
    # pulling it again on every rerun of this fragment -- to look for a key
    # that is not in it -- would be the most expensive no-op in the app.
    if USE_DESK:
        return
    try:
        data = _load(src)
    except Exception:                                     # noqa: BLE001
        return
    pine = (data.get("pine") or {}).get("SPX")
    if not pine:
        return                                            # scanner is older, or it failed
    with st.expander(f"TradingView Pine overlay — levels as of {data.get('ts', '?')} CT"):
        st.caption("Copy, then paste over the script in TradingView's Pine Editor. "
                   "Rebuilt by the scanner every cycle.")
        if st.button("Rebuild from the latest cycle", key="pine_refresh"):
            st.rerun(scope="fragment")
        st.code(pine, language=None)


_pine()


# ---- footer -----------------------------------------------------------------
# Lives in dashboard_template.html now, as the last child of .wrap, so it
# trails every ticker view and the grid rather than sitting once at the very
# bottom of the Streamlit page below the Pine box (asked for 2026-09-27).
