from __future__ import annotations

import getpass
import os
import re
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from .models import ExtractedTable, SchoolResult
from .pagination import PagerState, pager_states
from .table_parser import normalize_table

DEFAULT_BASE_URL = "https://smp26.pesrp.edu.pk"
DEFAULT_CODES = (
    "32230155",
    "32230183",
    "32230566",
    "32230576",
    "32230763",
    "32230764",
)

TAB_SELECTOR = (
    '[role="tab"], [data-bs-toggle="tab"], [data-bs-toggle="pill"], '
    '[data-toggle="tab"], [data-toggle="pill"]'
)

#: Content switchers that are plain buttons/links, not declared tabs: the
#: portal's Milk/Biscuit pair is ``<button id="tab-milk">``. Used together with
#: TAB_SELECTOR when clicking a known tab label.
TAB_LIKE_SELECTOR = (
    '[id*="tab" i], [class*="nav-link" i], [class*="btn-group" i] > button'
)

PAGER_INFO_JS = r"""() => {
  // Report *structure* only; text parsing and page math live in Python so they
  // can be unit-tested without a browser. One record per <table>.
  const clean = value => String(value || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
  const visible = element => {
    if (!element) return false;
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  };
  const tables = Array.from(document.querySelectorAll('table'));

  return tables.map((table, tableIndex) => {
    const id = table.id || '';
    let infoNode = null;
    let pagerEl = null;
    let lengthEl = null;

    // Canonical DataTables association: <id>_info / <id>_paginate / <id>_length.
    if (id) {
      const byId = suffix => {
        const node = document.getElementById(id + suffix);
        return node && visible(node) ? node : null;
      };
      infoNode = byId('_info') || document.getElementById(id + '_info');
      pagerEl = byId('_paginate');
      lengthEl = byId('_length');
    }
    // Fallback: aria-describedby, the documented way to link a table to its info.
    if (!infoNode) {
      const described = (table.getAttribute('aria-describedby') || '').split(/\s+/).filter(Boolean);
      for (const candidate of described) {
        const node = document.getElementById(candidate);
        // Reject an info node that belongs to a different table.
        const owner = /^(.*)_info$/.exec(candidate);
        if (node && (!owner || owner[1] === id)) { infoNode = node; break; }
      }
    }

    let lengthValue = null;
    let lengthHasAll = false;
    if (lengthEl) {
      const select = lengthEl.querySelector('select');
      if (select) {
        lengthValue = select.value;
        lengthHasAll = Array.from(select.options).some(option => String(option.value) === '-1');
      }
    }

    // Page markers: data-dt-idx on the anchors, li.active for the current page.
    const numericIdxs = [];
    let activeIdx = null;
    if (pagerEl) {
      pagerEl.querySelectorAll('a').forEach(anchor => {
        const raw = anchor.getAttribute('data-dt-idx');
        const text = clean(anchor.innerText || anchor.textContent);
        let idx = null;
        if (raw !== null && raw !== '' && !Number.isNaN(Number(raw))) idx = Number(raw);
        else if (/^\d+$/.test(text)) idx = Number(text) - 1;
        if (idx === null) return;
        numericIdxs.push(idx);
        const li = anchor.closest('li');
        const active = anchor.getAttribute('aria-current') === 'page' ||
          !!(li && li.classList.contains('active'));
        if (active) activeIdx = idx;
      });
    }

    return {
      tableIndex,
      tableId: id,
      infoText: infoNode ? clean(infoNode.innerText || infoNode.textContent) : '',
      hasPager: !!pagerEl,
      hasLength: !!lengthEl,
      lengthValue,
      lengthHasAll,
      numericIdxs,
      activeIdx,
    };
  });
}"""

TABLE_SNAPSHOT_JS = r"""() => {
  const clean = value => String(value || '').replace(/\u00a0/g, ' ').replace(/\s+/g, ' ').trim();
  const cellText = cell => {
    const clone = cell.cloneNode(true);
    clone.querySelectorAll('table').forEach(nested => nested.remove());
    return clean(clone.innerText || clone.textContent || '');
  };
  const sectionHeading = table => {
    const headingSelector = 'h1,h2,h3,h4,h5,h6,legend,.card-title,.panel-title,.section-title';
    for (let node = table; node && node !== document.body; node = node.parentElement) {
      for (let sibling = node.previousElementSibling; sibling; sibling = sibling.previousElementSibling) {
        if (sibling.matches(headingSelector)) return clean(sibling.innerText || sibling.textContent);
        const found = sibling.querySelector(headingSelector);
        if (found) return clean(found.innerText || found.textContent);
      }
    }
    return '';
  };
  return Array.from(document.querySelectorAll('table')).map((table, index) => {
    const rows = Array.from(table.querySelectorAll('tr'))
      .filter(row => row.closest('table') === table)
      .map(row => ({
        in_thead: !!(row.closest('thead') && row.closest('thead').closest('table') === table),
        cells: Array.from(row.children)
          .filter(cell => cell.tagName === 'TH' || cell.tagName === 'TD')
          .map(cell => ({
            text: cellText(cell),
            tag: cell.tagName,
            scope: cell.getAttribute('scope') || '',
            role: cell.getAttribute('role') || '',
            colspan: cell.colSpan || 1,
            rowspan: cell.rowSpan || 1
          }))
      }));
    const visible = element => {
      const style = getComputedStyle(element);
      const rect = element.getBoundingClientRect();
      if (style.display === 'none' || style.visibility === 'hidden') return false;
      if (rect.width > 0 && rect.height > 0) return true;
      // A table inside a hidden tab panel still matters once its tab is opened,
      // but its current rows are stale; report whether it is rendered now.
      return false;
    };
    const caption = table.caption ? clean(table.caption.innerText || table.caption.textContent) : '';
    const label = table.getAttribute('aria-label') || table.getAttribute('summary') || '';
    return {
      index,
      id: table.id || table.getAttribute('data-table-id') || table.getAttribute('data-dt-id') || '',
      classes: String(table.className || ''),
      visible: visible(table),
      title: caption || clean(label) || sectionHeading(table),
      rows
    };
  });
}"""

# Buttons that swap content can be styled as plain Bootstrap tabs, as
# data-bs-toggle controls, *or* as bare buttons driven by a custom script (the
# portal's Milk/Biscuit pair are plain <button id="tab-milk"> elements). The DOM
# cannot tell those apart from any other button, so the caller also tries
# buttons that sit next to a peer and reveal new tables when clicked.
TAB_SELECTOR_JS = (
    '[role="tab"], [data-bs-toggle="tab"], [data-bs-toggle="pill"], '
    '[data-toggle="tab"], [data-toggle="pill"]'
)

TAB_DESCRIPTORS_JS = r"""() => Array.from(document.querySelectorAll(
  '[role="tab"], [data-bs-toggle="tab"], [data-bs-toggle="pill"], [data-toggle="tab"], [data-toggle="pill"]'
)).map((element, index) => ({
  index,
  text: (element.innerText || element.textContent || '').replace(/\s+/g, ' ').trim(),
  href: element.getAttribute('href') || '',
  role: element.getAttribute('role') || '',
  toggle: element.getAttribute('data-bs-toggle') || element.getAttribute('data-toggle') || '',
  selected: element.getAttribute('aria-selected') === 'true',
  active: element.classList.contains('active') || !!(element.parentElement && element.parentElement.classList.contains('active'))
}))"""

#: Candidate content-switching buttons that are *not* declared tabs.
TAB_LIKE_CANDIDATES_JS = r"""() => {
  // Content switchers styled as plain buttons (e.g. id="tab-milk"). Only
  // considered when marked active, or grouped with a sibling control, so
  // ordinary action buttons are not clicked blindly.
  const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = element => {
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  };
  const declared = Array.from(document.querySelectorAll(
    '[role="tab"], [data-bs-toggle="tab"], [data-bs-toggle="pill"], [data-toggle="tab"], [data-toggle="pill"]'
  ));
  const all = Array.from(document.querySelectorAll('button, a[role="button"], [role="button"]'));
  const out = [];
  all.forEach((element, index) => {
    if (declared.includes(element)) return;
    if (!visible(element)) return;
    const label = clean(element.innerText || element.textContent);
    const id = element.id || '';
    const marker = `${label} ${id}`;
    const looksLikeTab = /(^|[-_\s])tab([-_\s]|$)/i.test(marker) ||
      /(^|\s)(nav-link|btn-group|segmented)(\s|$)/i.test(String(element.className || ''));
    const explicitlyActive = element.classList.contains('active') ||
      element.getAttribute('aria-selected') === 'true' ||
      element.getAttribute('aria-pressed') === 'true';
    const parent = element.parentElement;
    const siblingControls = parent
      ? Array.from(parent.children).filter(node => node !== element && node.matches('button, a')).length
      : 0;
    // Content switchers come in groups; a lone active button is something else
    // (a styled action button), so it is not treated as a view.
    if (siblingControls === 0) return;
    if (!looksLikeTab && !explicitlyActive) return;
    out.push({
      index,
      text: label,
      id: id,
      signature: [id, label].join('|'),
      active: explicitlyActive,
    });
  });
  return out;
}"""

COLLAPSE_CANDIDATES_JS = r"""() => {
  const selector = 'a,button,[role="button"]';
  const elements = Array.from(document.querySelectorAll(selector));
  const visible = element => {
    const style = getComputedStyle(element);
    const rect = element.getBoundingClientRect();
    return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
  };
  const candidates = [];
  elements.forEach((element, index) => {
    const toggle = element.getAttribute('data-bs-toggle') || element.getAttribute('data-toggle') || '';
    const expanded = element.getAttribute('aria-expanded');
    const controls = element.getAttribute('aria-controls') || '';
    const href = element.getAttribute('href') || '';
    const targetId = controls || (href.startsWith('#') ? href.slice(1) : '');
    const target = targetId ? document.getElementById(targetId) : null;
    const targetIsCollapse = !!(target && (
      target.classList.contains('collapse') || target.classList.contains('accordion-collapse')
    ));
    const targetIsOpen = !!(target && (
      target.classList.contains('show') || target.classList.contains('in')
    ));
    const targetLooksCollapsed = !!(target && (
      (targetIsCollapse && !targetIsOpen) ||
      target.hidden || target.getAttribute('aria-hidden') === 'true'
    ));
    const collapseControl = toggle === 'collapse' ||
      element.classList.contains('accordion-button') ||
      (expanded === 'false' && targetLooksCollapsed);
    const collapsed = expanded === 'false' || element.classList.contains('collapsed') || targetLooksCollapsed;
    const disabled = element.disabled || element.getAttribute('aria-disabled') === 'true' ||
      element.classList.contains('disabled') || !!(element.closest('li.disabled'));
    const localHref = !href || href === '#' || href.startsWith('#') || href.toLowerCase().startsWith('javascript:');
    // A control sitting next to a peer control in a button group is a content
    // switcher (tab/pill), not a collapse toggle. Without this the Milk/Biscuit
    // tabs were clicked here, clicking the already-open one timed out, and the
    // real tabs then looked "blocked".
    const parent = element.parentElement;
    const inControlGroup = !!(parent && Array.from(parent.children)
      .filter(node => node !== element && node.matches('button, a')).length > 0);
    if (inControlGroup) return;
    if (!collapseControl || !collapsed || disabled || !localHref || !visible(element)) return;
    const label = (element.innerText || element.textContent || '').replace(/\s+/g, ' ').trim();
    const signature = [element.id, toggle, controls, href, label].join('|');
    candidates.push({index, label, signature});
  });
  return candidates;
}"""

PAGE_DIGEST_JS = r"""() => Array.from(document.querySelectorAll('table'))
  .map(table => (table.innerText || table.textContent || '').replace(/\s+/g, ' ').trim())
  .join('\u0000')"""


class ExtractionError(RuntimeError):
    pass


class RateLimitedError(ExtractionError):
    pass


class AuthenticationError(ExtractionError):
    pass


def detail_url(base_url: str, emis_code: str) -> str:
    return urljoin(base_url.rstrip("/") + "/", f"school-detail/{emis_code}")


def _is_detail_path(url: str, code: str) -> bool:
    path = urlsplit(url).path.rstrip("/")
    return path.endswith(f"/school-detail/{code}")


def _visible_password(page: Any) -> bool:
    try:
        return page.locator('input[type="password"]:visible').count() > 0
    except Exception:
        return False


def _find_username_field(page: Any, password_field: Any | None = None) -> Any | None:
    roots = []
    if password_field is not None:
        try:
            form = password_field.locator("xpath=ancestor::form[1]")
            if form.count() > 0:
                roots.append(form)
        except Exception:
            pass
    roots.append(page)

    preferred = re.compile(r"user|email|login|account", re.I)
    excluded_types = {"password", "hidden", "submit", "button", "checkbox", "radio", "search"}
    for root in roots:
        inputs = root.locator("input:visible")
        candidates: list[tuple[int, Any]] = []
        for index in range(inputs.count()):
            locator = inputs.nth(index)
            input_type = (locator.get_attribute("type") or "text").lower()
            if input_type in excluded_types:
                continue
            attributes = " ".join(
                [input_type]
                + [
                    locator.get_attribute(name) or ""
                    for name in ("name", "id", "placeholder", "autocomplete", "aria-label")
                ]
            )
            if (locator.get_attribute("autocomplete") or "").lower() == "username":
                score = 0
            elif preferred.search(attributes):
                score = 1
            elif input_type == "email":
                score = 2
            else:
                score = 3
            candidates.append((score, locator))

        if candidates:
            candidates.sort(key=lambda item: item[0])
            return candidates[0][1]
    return None


def _get_credentials(non_interactive: bool) -> tuple[str, str]:
    username = os.environ.get("SMP_USERNAME", "").strip()
    password = os.environ.get("SMP_PASSWORD", "")

    if not username:
        if non_interactive:
            raise AuthenticationError("SMP_USERNAME is required in non-interactive mode.")
        username = input("Portal username: ").strip()
    if not password:
        if non_interactive:
            raise AuthenticationError("SMP_PASSWORD is required in non-interactive mode.")
        password = getpass.getpass("Portal password (input is hidden): ")

    if not username or not password:
        raise AuthenticationError("Both username and password are required to sign in.")
    return username, password


#: How long a committed document may take to finish streaming its HTML. A
#: ``commit``-based navigation returns while the body is still arriving, so
#: capturing immediately after it found zero tables on a live run.
DOM_READY_WAIT_MS = 15000
#: How long to give the page to render its tables once the DOM is ready.
TABLE_READY_WAIT_MS = 15000


def _wait_for_dom(page: Any, timeout_ms: int = DOM_READY_WAIT_MS) -> bool:
    """Wait for the HTML to be parsed (``DOMContentLoaded``-equivalent).

    ``readyState`` reaching ``interactive`` means the whole document has been
    parsed and jQuery/DataTables can initialise. Sub-resources may still be
    loading; that is fine and is not waited on.
    """
    try:
        page.wait_for_function(
            "() => document.readyState !== 'loading'", timeout=timeout_ms
        )
        return True
    except Exception:
        return False


def _wait_for_tables(page: Any, timeout_ms: int = TABLE_READY_WAIT_MS) -> bool:
    """Wait until the page has rendered at least one table."""
    try:
        page.wait_for_selector("table", state="attached", timeout=timeout_ms)
    except Exception:
        pass
    try:
        return page.locator("table").count() > 0
    except Exception:
        return False


def _settle(page: Any, short_wait_ms: int = 350) -> None:
    """Finish rendering a committed page without waiting on sub-resources."""
    dom_ready = _wait_for_dom(page)
    page.wait_for_timeout(short_wait_ms)
    # A page with no tables is either still building them (DataTables draws
    # them after its own script loads) or genuinely empty; give it the window
    # and let the caller decide.
    try:
        if page.locator("table").count() == 0 and dom_ready:
            _wait_for_tables(page)
    except Exception:
        pass


# The portal has been seen to stop answering GitHub-hosted runners outright,
# so two attempts with a single short wait were not enough to ride out a
# transient outage. Three attempts with growing backoff survive a blip while
# still failing a real outage in a bounded time. 429 (rate limiting) and other
# 4xx answers keep failing fast: retrying those only annoys the portal.
GOTO_ATTEMPTS = 3
GOTO_BACKOFF_SECONDS = (1.5, 4.0)

# ``page.goto`` waits for a *load state*, not for the response. The portal's
# pages pull in third-party scripts and analytics whose requests can hang for
# minutes from a GitHub runner (the preflight curl gets a 200 in ~2 s while the
# browser sits waiting). A ``domcontentloaded`` wait then burns the whole
# navigation timeout and fails the run even though the HTML arrived and every
# table the extractor reads is already in the DOM.
#
# So navigation is committed against the *response*: the first real load state
# is tried for a short window, and if the page has answered 2xx by then the
# navigation is accepted and the remaining settle happens in ``_settle``. Only
# when that window elapses is the page checked for usable tables before giving
# up, so a genuinely blank or stalled response still counts as a failure.
GOTO_FIRST_WAIT_FRACTION = 0.35
GOTO_FIRST_WAIT_MIN_MS = 8000
GOTO_FIRST_WAIT_MAX_MS = 20000
#: How long a page that timed out may take to finish rendering its tables.
GOTO_SALVAGE_WAIT_MS = 4000

#: How many times one school page is attempted before it is reported as failed.
#: A run holds a browser session across six schools; losing all of them because
#: the fourth hit a transient stall wasted a whole workflow run.
SCHOOL_ATTEMPTS = 3
SCHOOL_RETRY_DELAY_SECONDS = 3.0


def _first_wait_ms(timeout_ms: int) -> int:
    """The short initial load-state window inside one navigation attempt."""
    fraction = int(max(1, timeout_ms) * GOTO_FIRST_WAIT_FRACTION)
    return max(GOTO_FIRST_WAIT_MIN_MS, min(GOTO_FIRST_WAIT_MAX_MS, fraction))


def _page_document_state(page: Any) -> dict[str, Any]:
    """Describe the live document: whether it has a body and whether it is loaded.

    A navigation that committed but whose sub-resources are still loading
    leaves ``readyState`` at ``loading``/``interactive`` with the tables already
    rendered — exactly the state the portal stalls in. ``complete`` means the
    load event fired, so a timeout with ``complete`` is a real failure.
    """
    script = (
        "() => ({ body: !!(document && document.body), "
        "readyState: String(document && document.readyState || '') })"
    )
    # A navigation that is still committing destroys the execution context, so
    # a single evaluate can fail spuriously. Two short tries keep a committed
    # page from being misread as a blank one.
    for attempt in range(2):
        try:
            state = page.evaluate(script)
        except Exception:
            state = None
        if isinstance(state, dict):
            return state
        if attempt == 0:
            try:
                page.wait_for_timeout(400)
            except Exception:
                return {"body": False, "readyState": ""}
    return {"body": False, "readyState": ""}


def _page_has_content(page: Any) -> bool:
    """True when the response was stored as a document that is still loading.

    A response that arrived but whose body never started writing leaves an
    about:blank page; that must not be mistaken for a successfully rendered
    page. A document that already reached ``complete`` is a finished document,
    so a navigation timeout there is a real failure rather than a stall.
    """
    state = _page_document_state(page)
    return bool(state.get("body")) and str(state.get("readyState")) != "complete"


def _goto(page: Any, url: str, timeout_ms: int) -> Any:
    response = None
    last_exc: Exception | None = None
    attempt_errors: list[str] = []
    for attempt in range(GOTO_ATTEMPTS):
        if attempt:
            time.sleep(GOTO_BACKOFF_SECONDS[min(attempt - 1, len(GOTO_BACKOFF_SECONDS) - 1)])
        response = None
        first_wait_error: Exception | None = None
        try:
            # "commit" returns as soon as the response arrived and the
            # document started loading; it does not wait for every sub-resource
            # the portal pulls in. Rendering is then completed by _settle().
            response = page.goto(url, wait_until="commit", timeout=_first_wait_ms(timeout_ms))
        except Exception as exc:
            first_wait_error = exc

        status = _response_status(response) if response is not None else None
        on_requested_document = _same_document(page, url)
        if status is None and on_requested_document:
            # ``goto`` raised mid-navigation: the browser may still have
            # committed the response, so read the live document's status.
            # Only do this when the document is the requested URL — otherwise
            # the previous school's page would be mistaken for this one.
            status = _current_response_status(page)

        if status == 429:
            raise RateLimitedError("Portal returned HTTP 429; stopping to avoid overloading it.")
        if status is not None and status >= 500:
            last_exc = first_wait_error
            attempt_errors.append(f"HTTP {status}")
            if attempt < GOTO_ATTEMPTS - 1:
                continue
            raise ExtractionError(
                f"Portal returned HTTP {status} for the requested page "
                f"after {GOTO_ATTEMPTS} attempts."
            )
        if status is not None and status >= 400:
            raise ExtractionError(f"Portal returned HTTP {status} for the requested page.")

        if first_wait_error is not None:
            # ``goto`` did not reach "commit" inside the short window. The
            # navigation is not cancelled by the timeout, so the response may
            # have landed a moment later: judge the document itself rather than
            # the timeout alone.
            # window. If the response arrived and the saved document has a
            # body, the page is usable: give it a bounded chance to render its
            # tables and accept it. Otherwise this attempt really failed.
            usable = (
                on_requested_document
                and _page_has_content(page)
                and (status is None or 200 <= status < 400)
            )
            if usable:
                _settle(page, short_wait_ms=GOTO_SALVAGE_WAIT_MS)
                if _wait_for_tables(page, GOTO_SALVAGE_WAIT_MS):
                    return response
            last_exc = first_wait_error
            # Keep the per-attempt error names: a mix of, say, connection
            # resets and timeouts points at a firewall, while uniform timeouts
            # point at a stalled server. The summary carries this into
            # failure_report.json, which is the only failure evidence the CI
            # artifact keeps.
            attempt_errors.append(type(first_wait_error).__name__)
            continue

        last_exc = None
        attempt_errors = []
        _settle(page)
        return response

    if last_exc is not None:
        detail = ", ".join(attempt_errors) or type(last_exc).__name__
        raise ExtractionError(
            f"Navigation failed after {GOTO_ATTEMPTS} attempts "
            f"(errors: {detail}; last: {type(last_exc).__name__})."
        ) from last_exc
    return response


#: Hosts that are never needed to render a table. A request to one of these can
#: hang for minutes (ad blockers, tracker outages, corporate DNS) and stall the
#: page's load event — which is exactly what made navigation time out while the
#: HTML itself had already arrived. They are aborted, not waited on. The portal's
#: own hosts are never in this list, and ``SMP_KEEP_THIRD_PARTY=1`` disables it.
TRACKER_HOST_SUFFIXES = (
    "google-analytics.com",
    "googletagmanager.com",
    "googlesyndication.com",
    "doubleclick.net",
    "facebook.net",
    "facebook.com",
    "hotjar.com",
    "hotjar.io",
    "clarity.ms",
    "mixpanel.com",
    "segment.io",
    "segment.com",
    "amplitude.com",
    "sentry.io",
    "newrelic.com",
    "nr-data.net",
    "intercom.io",
    "crisp.chat",
    "tawk.to",
    "zendesk.com",
    "cloudflareinsights.com",
    "quantserve.com",
    "scorecardresearch.com",
)


def is_tracker_request(url: str, portal_host: str, keep_third_party: bool = False) -> bool:
    """True when ``url`` may be blocked without affecting table extraction."""
    if keep_third_party:
        return False
    try:
        host = (urlsplit(url).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    portal = (portal_host or "").lower()
    if portal and (host == portal or host.endswith("." + portal)):
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in TRACKER_HOST_SUFFIXES)


def _install_tracker_router(context: Any, base_url: str) -> str:
    """Abort tracker requests in a browser context; return what was installed.

    Returns a short description for the run log, or ``""`` when disabled or
    unsupported. Routing failures are ignored: the extractor must still run on a
    Playwright build without ``context.route``.
    """
    keep = os.environ.get("SMP_KEEP_THIRD_PARTY", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if keep:
        return ""
    portal_host = urlsplit(base_url).hostname or ""

    def _handler(route: Any) -> None:
        try:
            url = route.request.url
        except Exception:
            url = ""
        if is_tracker_request(url, portal_host):
            try:
                route.abort()
                return
            except Exception:
                pass
        try:
            route.continue_()
        except Exception:
            pass

    try:
        context.route("**/*", _handler)
    except Exception:
        return ""
    return f"blocking third-party tracker requests for {portal_host or 'the portal'}"


def _same_document(page: Any, url: str) -> bool:
    """True when the page's current main-frame URL is ``url`` (ignoring query)."""
    try:
        current = urlsplit(str(page.url or ""))
    except Exception:
        return False
    target = urlsplit(url)
    return (
        current.scheme == target.scheme
        and current.netloc == target.netloc
        and current.path.rstrip("/") == target.path.rstrip("/")
    )


def _response_status(response: Any) -> int | None:
    try:
        status = getattr(response, "status", None)
    except Exception:
        return None
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _current_response_status(page: Any) -> int | None:
    """Status of the live document, for helpers that return no response object."""
    try:
        response = page.evaluate(
            """() => {
              const entry = performance.getEntriesByType('navigation')[0];
              return entry ? Number(entry.responseStatus) || 0 : 0;
            }"""
        )
    except Exception:
        return None
    try:
        status = int(response or 0)
    except (TypeError, ValueError):
        return None
    return status or None


#: Selectors for a login form's submit control, most specific first. The portal,
#: and the Bootstrap/Laravel scaffolding around it, has used all of these.
SUBMIT_SELECTORS = (
    'button[type="submit"]:visible',
    'input[type="submit"]:visible',
    "form button:visible",
    "[class*=login] button:visible",
    "[class*=signin] button:visible",
    "button:visible",
)


def _fill_field(field: Any, value: str) -> None:
    """Fill a field the way a keyboard would, tolerating a re-rendering form.

    ``fill`` fails when the element is detached or not yet actionable (a form
    that renders its handlers late). ``type``/JS assignment are progressively
    less faithful but keep sign-in working when the field is only briefly
    unstable.
    """
    try:
        field.fill(value, timeout=5000)
        return
    except Exception:
        pass
    try:
        field.click(timeout=3000)
        field.type(value, delay=20, timeout=8000)
        return
    except Exception:
        pass
    field.evaluate(
        """(element, value) => {
          element.value = value;
          element.dispatchEvent(new Event('input', { bubbles: true }));
          element.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        value,
    )


def _submit_login(page: Any, non_interactive: bool) -> None:
    password_field = page.locator('input[type="password"]:visible').first
    username_field = _find_username_field(page, password_field)
    if username_field is None:
        raise AuthenticationError(
            "A login form was detected, but no visible username field could be identified."
        )

    username, password = _get_credentials(non_interactive)
    try:
        _fill_field(username_field, username)
        _fill_field(password_field, password)
    except Exception as exc:
        raise AuthenticationError("Could not fill the detected login form.") from exc

    # Submit through whatever the form offers. The old code clicked one
    # `button[type=submit]` and gave up when *that click* timed out, even
    # though pressing Enter, or a plain form submit, would have signed in.
    attempts: list[str] = []
    submitted = False
    for selector in SUBMIT_SELECTORS:
        try:
            control = page.locator(selector).first
            if control.count() == 0 or not control.is_visible():
                continue
        except Exception:
            continue
        try:
            control.click(timeout=5000)
            submitted = True
            break
        except Exception as exc:  # noqa: PERF203 - one control at a time
            attempts.append(f"{selector}: {type(exc).__name__}")

    if not submitted:
        # Enter in the password field is what a person would do, and it works
        # even when the submit control is covered by an overlay.
        try:
            password_field.press("Enter", timeout=5000)
            submitted = True
        except Exception as exc:
            attempts.append(f"Enter: {type(exc).__name__}")

    if not submitted:
        # Last resort: submit the enclosing form directly. No click, no
        # actionability check, nothing to time out.
        try:
            submitted = bool(
                page.evaluate(
                    """() => {
                      const input = document.querySelector('input[type="password"]');
                      const form = input && input.closest('form');
                      if (!form) return false;
                      if (typeof form.requestSubmit === 'function') form.requestSubmit();
                      else form.submit();
                      return true;
                    }"""
                )
            )
        except Exception as exc:
            attempts.append(f"form submit: {type(exc).__name__}")

    if not submitted:
        detail = "; ".join(attempts) or "no submit control was found"
        raise AuthenticationError(
            f"Could not submit the detected login form ({detail})."
        )

    _settle(page, short_wait_ms=700)
    if _visible_password(page):
        raise AuthenticationError(
            "The portal still shows a password field after sign-in. Check the account details or portal response."
        )


#: How many times the whole sign-in dance is attempted. A form that renders its
#: handlers late can swallow the first submit without any error, and losing the
#: entire run to that was the outcome of the 2026-12-10 failure.
LOGIN_ATTEMPTS = 2


def _ensure_authenticated(
    page: Any,
    base_url: str,
    first_code: str,
    timeout_ms: int,
    non_interactive: bool,
) -> None:
    target = detail_url(base_url, first_code)
    last_error: AuthenticationError | None = None

    for attempt in range(LOGIN_ATTEMPTS):
        if attempt:
            time.sleep(SCHOOL_RETRY_DELAY_SECONDS)
            try:
                page.goto("about:blank", timeout=min(timeout_ms, 10000))
            except Exception:
                pass
        _goto(page, target, timeout_ms)

        if _visible_password(page):
            _submit_login(page, non_interactive)
            _goto(page, target, timeout_ms)
        elif not _is_detail_path(page.url, first_code):
            # Some portals redirect a protected detail URL to the landing page
            # before exposing the login form there.
            _goto(page, base_url, timeout_ms)
            if _visible_password(page):
                _submit_login(page, non_interactive)
                _goto(page, target, timeout_ms)

        if _visible_password(page):
            last_error = AuthenticationError(
                "The portal is still requesting a sign-in."
            )
            continue
        if not _is_detail_path(page.url, first_code):
            last_error = AuthenticationError(
                "Could not reach the requested school detail page after sign-in."
            )
            continue
        return

    raise last_error or AuthenticationError("Could not sign in to the portal.")


def _capture_tables(
    page: Any,
    result: SchoolResult,
    table_map: dict[tuple[str, str, tuple[str, ...]], ExtractedTable],
    context: str,
) -> None:
    # Only the requested school's document may be read. If the browser is still
    # showing another page (a slow swap, a redirect, a re-render), capturing
    # here would attribute foreign rows to this EMIS code; the caller's retry
    # loop re-navigates instead.
    if not _is_detail_path(page.url, result.emis_code):
        raise ExtractionError(
            "Refusing to capture tables: the page is no longer the requested "
            f"school detail page ({urlsplit(page.url).path or 'unknown path'})."
        )
    snapshots = page.evaluate(TABLE_SNAPSHOT_JS)
    for snapshot in snapshots:
        # Hidden tab panels keep whatever was rendered last; capturing them would
        # attribute stale rows to a table that has not been visited yet. Each view
        # is captured explicitly while it is visible instead.
        if snapshot.get("visible") is False:
            continue
        table = normalize_table(snapshot, result.emis_code, page.url, context)
        key = (table.table_ref, table.title, tuple(table.headers))
        existing = table_map.get(key)
        if existing is None:
            table_map[key] = table
            result.tables = sorted(
                table_map.values(), key=lambda item: (item.table_index, item.title.casefold())
            )
            continue
        existing.add_snapshot(table.rows, page.url, context)
        if table.table_index < existing.table_index:
            existing.table_index = table.table_index
        result.tables = sorted(
            table_map.values(), key=lambda item: (item.table_index, item.title.casefold())
        )


def _tab_descriptors(page: Any, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    try:
        return page.evaluate(TAB_DESCRIPTORS_JS)
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"Could not inspect page tabs ({type(exc).__name__}).")
        return []


def _same_school_route(page_url: str, href: str, code: str) -> bool:
    if not href or href == "#" or href.startswith("#") or href.lower().startswith("javascript:"):
        return True
    candidate = urlsplit(urljoin(page_url, href))
    current = urlsplit(page_url)
    return candidate.netloc == current.netloc and candidate.path.rstrip("/") == current.path.rstrip("/") and _is_detail_path(candidate.geturl(), code)


def _click_tab(
    page: Any,
    descriptor: dict[str, Any],
    detail_page_url: str,
    code: str,
    timeout_ms: int,
) -> tuple[bool, str]:
    label = " ".join(str(descriptor.get("text", "")).split()) or "unnamed tab"
    href = str(descriptor.get("href", ""))
    if not _same_school_route(page.url, href, code):
        return False, label

    try:
        # Match on the tab's label/href instead of a positional index: the DOM
        # can re-render between inspection and click, shifting indices. The
        # portal's Milk/Biscuit switch can be a declared tab *or* the tab-like
        # button pair, so both selector families are searched.
        locator = page.locator(f"{TAB_SELECTOR}, {TAB_LIKE_SELECTOR}").filter(
            has_text=label if label != "unnamed tab" else None
        ).first
        if locator.count() == 0 or not locator.is_visible():
            return False, label
        active_state = locator.evaluate(
            "el => el.getAttribute('aria-selected') === 'true' || "
            "el.getAttribute('aria-pressed') === 'true' || "
            "el.classList.contains('active') || "
            "!!(el.parentElement && el.parentElement.classList.contains('active'))"
        )
        if not active_state:
            before_digest = page.evaluate(PAGE_DIGEST_JS)
            try:
                locator.click(timeout=min(timeout_ms, 6000))
            except Exception:
                # A covered or mid-re-render control still accepts a DOM click;
                # the previous code gave up here and silently lost the panel's
                # tables (the 2026-12-10 export shipped 5 tables per school).
                clicked = locator.evaluate(
                    "el => { el.click(); return true; }"
                )
                if not clicked:
                    raise
            _settle(page, short_wait_ms=350)
            if page.evaluate(PAGE_DIGEST_JS) == before_digest:
                # The click produced no render change; one more settle window
                # for a slow panel swap before declaring the tab unusable.
                page.wait_for_timeout(1200)
                if page.evaluate(PAGE_DIGEST_JS) == before_digest:
                    return False, label
        if not _is_detail_path(page.url, code):
            _goto(page, detail_page_url, timeout_ms)
            return False, label
        return True, label
    except Exception:
        return False, label


def _expand_collapsed_sections(
    page: Any,
    result: SchoolResult,
    table_map: dict[tuple[str, str, tuple[str, ...]], ExtractedTable],
    context: str,
    detail_page_url: str,
    max_interactions: int = 100,
    timeout_ms: int = 45000,
) -> None:
    blocked: set[str] = set()
    clicks = 0
    while clicks < max_interactions:
        try:
            candidates = page.evaluate(COLLAPSE_CANDIDATES_JS)
        except Exception as exc:
            result.warnings.append(
                f"Could not inspect expandable sections ({type(exc).__name__})."
            )
            return
        candidate = next(
            (item for item in candidates if item.get("signature") not in blocked), None
        )
        if candidate is None:
            break

        signature = str(candidate.get("signature", ""))
        before_url = page.url
        try:
            handle = page.evaluate_handle(
                """signature => {
                  const all = Array.from(document.querySelectorAll('a,button,[role="button"]'));
                  return all.find(element => {
                    const toggle = element.getAttribute('data-bs-toggle') || element.getAttribute('data-toggle') || '';
                    const controls = element.getAttribute('aria-controls') || '';
                    const href = element.getAttribute('href') || '';
                    const label = (element.innerText || element.textContent || '').replace(/\\s+/g, ' ').trim();
                    return [element.id, toggle, controls, href, label].join('|') === signature;
                  }) || null;
                }""",
                signature,
            )
            element = handle.as_element()
            if element is None:
                blocked.add(signature)
                continue
            element.click(timeout=4500)
            _settle(page, short_wait_ms=300)
            clicks += 1
        except Exception as exc:
            result.warnings.append(
                f"Could not activate an expandable section ({type(exc).__name__})."
            )
            blocked.add(signature)
            continue

        if not _is_detail_path(page.url, result.emis_code):
            result.warnings.append("A collapsed-section control navigated away; returned to the school page.")
            _goto(page, detail_page_url, timeout_ms)
            break

        _capture_tables(page, result, table_map, f"{context}; expanded section")
        if page.url == before_url:
            # If the control remains collapsed, do not repeatedly click it.
            still_collapsed = page.evaluate(
                """signature => {
                  const all = Array.from(document.querySelectorAll('a,button,[role="button"]'));
                  return all.some(element => {
                    const toggle = element.getAttribute('data-bs-toggle') || element.getAttribute('data-toggle') || '';
                    const controls = element.getAttribute('aria-controls') || '';
                    const href = element.getAttribute('href') || '';
                    const label = (element.innerText || element.textContent || '').replace(/\\s+/g, ' ').trim();
                    const current = [element.id, toggle, controls, href, label].join('|');
                    return current === signature && (element.getAttribute('aria-expanded') === 'false' || element.classList.contains('collapsed'));
                  });
                }""",
                signature,
            )
            if still_collapsed:
                blocked.add(signature)

    if clicks >= max_interactions:
        try:
            remaining = [
                item
                for item in page.evaluate(COLLAPSE_CANDIDATES_JS)
                if item.get("signature") not in blocked
            ]
        except Exception:
            remaining = []
        if remaining:
            result.warnings.append("Stopped expanding sections at the configured safety limit.")


def _pager_records(page: Any, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    """Raw per-table pager structure, straight from the rendered DOM."""
    try:
        return page.evaluate(PAGER_INFO_JS)
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"Could not inspect pagination controls ({type(exc).__name__}).")
        return []


def _current_pagers(page: Any, warnings: list[str] | None = None) -> dict[int, PagerState]:
    return pager_states(_pager_records(page, warnings))


def _set_page_length_all(page: Any, table_id: str) -> bool:
    """Ask DataTables to render every row at once via its length selector.

    ``select_option`` dispatches the native ``change`` event, which is what the
    DataTables/jQuery listener reacts to.
    """
    if not table_id:
        return False
    try:
        locator = page.locator(f"#{table_id}_length select").first
        if locator.count() == 0:
            return False
        locator.select_option("-1", timeout=5000)
        _settle(page, short_wait_ms=450)
        return True
    except Exception:
        return False


def _view_candidates(page: Any, warnings: list[str] | None = None) -> list[dict[str, Any]]:
    """Content-switching controls, declared tabs first, then tab-like buttons."""
    views: list[dict[str, Any]] = []
    for tab in _tab_descriptors(page, warnings):
        href = str(tab.get("href") or "")
        is_local = not href or href.startswith("#")
        declared = tab.get("role") == "tab" or tab.get("toggle") in {"tab", "pill"}
        if is_local and declared:
            label = " ".join(str(tab.get("text") or "").split()) or "unnamed tab"
            views.append(
                {
                    "kind": "tab",
                    "descriptor": tab,
                    "label": label,
                    "signature": str(tab.get("signature") or label),
                    "declared": True,
                    "active": bool(tab.get("active") or tab.get("selected")),
                }
            )
    try:
        extras = page.evaluate(TAB_LIKE_CANDIDATES_JS)
    except Exception as exc:
        if warnings is not None:
            warnings.append(f"Could not inspect tab-like buttons ({type(exc).__name__}).")
        extras = []
    seen = {view["label"] for view in views}
    for extra in extras or []:
        label = " ".join(str(extra.get("text") or "").split()) or str(extra.get("id") or "")
        if not label or label in seen:
            continue
        seen.add(label)
        views.append(
            {
                "kind": "button",
                "descriptor": extra,
                "label": label,
                "signature": str(extra.get("signature") or label),
                "declared": False,
                "active": bool(extra.get("active")),
            }
        )
    return views


def _activate_view(
    page: Any,
    view: dict[str, Any],
    detail_page_url: str,
    code: str,
    timeout_ms: int,
) -> tuple[str, bool]:
    """Click a view's control; return ``(label, activated)``."""
    label = str(view.get("label") or "unnamed tab")
    if view.get("kind") == "tab":
        clicked, resolved = _click_tab(
            page, view["descriptor"], detail_page_url, code, timeout_ms
        )
        return resolved, clicked

    signature = str(view.get("signature") or label)
    try:
        handle = page.evaluate_handle(
            """signature => {
              const clean = value => String(value || '').replace(/\\s+/g, ' ').trim();
              const all = Array.from(document.querySelectorAll('button, a[role="button"], [role="button"]'));
              return all.find(element => [element.id || '', clean(element.innerText || element.textContent)].join('|') === signature) || null;
            }""",
            signature,
        )
        element = handle.as_element()
        if element is None:
            return label, False
        before_digest = page.evaluate(PAGE_DIGEST_JS)
        try:
            element.click(timeout=min(timeout_ms, 6000))
        except Exception:
            # The control may be covered by an overlay or mid-re-render; a DOM
            # click is exactly what a person's click ends up doing anyway.
            element.evaluate("el => el.click()")
        _settle(page, short_wait_ms=400)
        after_digest = page.evaluate(PAGE_DIGEST_JS)
        if after_digest == before_digest and not view.get("active"):
            # Clicking must change what is rendered. A no-op click would make the
            # next capture attribute this panel's rows to the other table.
            page.wait_for_timeout(1200)
            if page.evaluate(PAGE_DIGEST_JS) == before_digest:
                return label, False
    except Exception:
        return label, False
    if not _is_detail_path(page.url, code):
        _goto(page, detail_page_url, timeout_ms)
        return label, False
    return label, True


def _load_view(
    page: Any,
    result: SchoolResult,
    table_map: dict[tuple[str, str, tuple[str, ...]], ExtractedTable],
    context: str,
    detail_page_url: str,
    max_pages: int,
    timeout_ms: int,
) -> None:
    """Capture the current view once, then complete every table in it."""
    _capture_tables(page, result, table_map, context)
    _paginate_current_view(
        page, result, table_map, context, detail_page_url, max_pages, timeout_ms
    )
    _tag_view_pagers(page, result, context)


def _tag_view_pagers(page: Any, result: SchoolResult, context: str) -> None:
    """Attach each table's own totals and remember which view they came from.

    ``TABLE_SNAPSHOT_JS`` and ``PAGER_INFO_JS`` both index tables in whole-document
    order, so matching on that index is exact — no guessing from list positions,
    which mis-associated totals when a tab hid one of the tables.
    """
    pagers = _current_pagers(page, result.warnings)
    by_index = {table.table_index: table for table in result.tables}
    for index, pager in pagers.items():
        table = by_index.get(index)
        if table is None:
            continue
        table.rows_expected = pager.total_rows
        table.pages_expected = pager.page_count
        table.pager_view = context
        table.pager_kind = "numbered-pages" if pager.has_pager else "single-page"
        # Count rendered page states for this view, not every capture: the
        # "show all" snapshot is one state even though it follows page 1.
        page_states = [
            c
            for c in table.capture_contexts
            if c.startswith(context) and ("; page " in c or c == context)
        ]
        table.pages_captured = max(1, len(page_states))


def _has_capture_warnings(warnings: list[str]) -> bool:
    """True when a warning describes a UI control that could not be driven.

    Retry notes are excluded: they describe a recovered failure, not a gap.
    """
    return any(
        "Could not activate" in warning
        or "did not change the rendered tables" in warning
        or "Stopped expanding sections" in warning
        or "Stopped pagination after" in warning
        for warning in warnings
    )


def _report_incomplete(result: SchoolResult) -> None:
    """Warn (and later downgrade status) for every short capture."""
    for table in result.incomplete_tables:
        result.warnings.append(
            f"Incomplete table capture: {table.title} "
            f"({table.row_count} of {table.rows_expected} rows)."
        )
    for label in result.uncaptured_views:
        result.warnings.append(
            f"Incomplete capture: the tab {label!r} could not be opened, so its "
            "tables were not exported."
        )


def _paginate_current_view(
    page: Any,
    result: SchoolResult,
    table_map: dict[tuple[str, str, tuple[str, ...]], ExtractedTable],
    context: str,
    detail_page_url: str,
    max_pages: int,
    timeout_ms: int,
) -> None:
    """Capture every page of every paginated table in the current view.

    Each table is driven through its own pager (``<id>_length`` /
    ``<id>_paginate`` / ``<id>_info``), so one table's pager never advances
    another table's rows. The portal's "Showing 1 to 5 of 18 entries" line is
    the source of truth for how many rows the export should contain.
    """
    _capture_tables(page, result, table_map, f"{context}; page 1")
    pagers = _current_pagers(page, result.warnings)

    for index in sorted(pagers):
        pager = pagers[index]
        if not pager.is_paginated:
            continue
        label = pager.table_id or f"table #{index + 1}"
        pages_expected = pager.page_count or 1

        # Fast path: "All" in the length selector renders the table in one go.
        # Selecting it can raise if the select is replaced by a re-render, which
        # is why the caller falls back to walking pages.
        if pager.can_show_all and _set_page_length_all(page, pager.table_id):
            _capture_tables(page, result, table_map, f"{context}; {label}; show all")
            refreshed = _current_pagers(page, result.warnings).get(index)
            if refreshed is not None:
                pager = refreshed
                pagers[index] = refreshed
            if not pager.is_paginated:
                continue

        blocked: set[str] = set()
        clicks = 0
        visited = {pager.current_page if pager.current_page is not None else 0}
        while clicks < max_pages:
            candidates = _page_step_candidates(
                page, pager.table_id, result.emis_code, visited
            )
            candidate = next(
                (item for item in candidates if item.get("signature") not in blocked),
                None,
            )
            if candidate is None:
                break

            before_url = page.url
            try:
                before_digest = page.evaluate(PAGE_DIGEST_JS)
                # Click an element handle resolved by identity. Re-querying by
                # positional index races with any DOM re-render in between.
                handle = page.evaluate_handle(
                    """signature => {
                      const clean = value => String(value || '').replace(/\\s+/g, ' ').trim();
                      const all = Array.from(document.querySelectorAll('a,button,[role="button"]'));
                      return all.find(element => {
                        const text = clean(element.innerText || element.textContent);
                        return [element.getAttribute('aria-controls') || '', text].join('|') === signature;
                      }) || null;
                    }""",
                    candidate["signature"],
                )
                element = handle.as_element()
                if element is None:
                    blocked.add(str(candidate.get("signature", "")))
                    continue
                element.click(timeout=min(timeout_ms, 7000))
                clicks += 1
                _settle(page, short_wait_ms=450)
            except Exception as exc:
                result.warnings.append(
                    f"Could not activate a pagination control ({type(exc).__name__})."
                )
                blocked.add(str(candidate.get("signature", "")))
                continue

            if not _is_detail_path(page.url, result.emis_code):
                result.warnings.append(
                    "A pagination control left the requested school page; returned to it."
                )
                _goto(page, detail_page_url, timeout_ms)
                break

            after_digest = page.evaluate(PAGE_DIGEST_JS)
            if page.url == before_url and before_digest == after_digest:
                # One more chance for an asynchronous re-render before giving up.
                page.wait_for_timeout(700)
                after_digest = page.evaluate(PAGE_DIGEST_JS)
                if page.url == before_url and before_digest == after_digest:
                    result.warnings.append(
                        "A pagination control did not change the rendered tables; stopped that control."
                    )
                    blocked.add(str(candidate.get("signature", "")))
                    continue

            page_index = candidate.get("pageIndex")
            visited.add(int(page_index) if page_index is not None else len(visited))
            _capture_tables(
                page,
                result,
                table_map,
                f"{context}; {label}; page {len(visited)} of {pages_expected}",
            )

        if clicks >= max_pages:
            result.warnings.append(
                f"Stopped pagination after the configured limit of {max_pages} page advances."
            )


def _page_step_candidates(
    page: Any, table_id: str, code: str, visited: set[int]
) -> list[dict[str, Any]]:
    """Next unvisited page button inside one table's pager."""
    try:
        raw = page.evaluate(
            """([tableId, visited]) => {
              const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
              const pager = tableId ? document.getElementById(tableId + '_paginate') : null;
              const scope = pager || document.querySelector('[class*="pagination" i]');
              if (!scope) return [];
              const seen = new Set(visited);
              const out = [];
              scope.querySelectorAll('a,button').forEach(element => {
                const text = clean(element.innerText || element.textContent);
                const dtIdx = element.getAttribute('data-dt-idx');
                const aria = element.getAttribute('aria-label') || '';
                const rel = element.getAttribute('rel') || '';
                const classes = String(element.className || '');
                const li = element.closest('li');
                const disabled = element.disabled ||
                  element.getAttribute('aria-disabled') === 'true' ||
                  classes.split(/\s+/).includes('disabled') ||
                  !!(li && (li.classList.contains('disabled') || li.getAttribute('aria-disabled') === 'true'));
                if (disabled) return;
                const isNext = /\bnext\b/i.test(text + ' ' + aria) ||
                  /^(>|>>|›|»|→)$/.test(text) ||
                  /(^|\s)next(\s|$)/i.test(classes) || /(^|\s)next(\s|$)/i.test(rel);
                const isPrev = /\b(previous|prev)\b/i.test(text + ' ' + aria) ||
                  /^(<|<<|‹|«|←)$/.test(text) ||
                  /(^|\s)previous(\s|$)/i.test(classes);
                let pageIndex = null;
                if (dtIdx !== null && dtIdx !== '' && !Number.isNaN(Number(dtIdx))) pageIndex = Number(dtIdx);
                else if (/^\d+$/.test(text)) pageIndex = Number(text) - 1;
                const active = !!(li && li.classList.contains('active')) ||
                  element.getAttribute('aria-current') === 'page';
                if (active) return;
                if (pageIndex !== null && seen.has(pageIndex)) return;
                if (pageIndex === null && !isNext) return;
                if (isPrev && pageIndex === null) return;
                out.push({
                  pageIndex,
                  next: isNext,
                  signature: [element.getAttribute('aria-controls') || '', text].join('|'),
                });
              });
              out.sort((a, b) => {
                if (a.pageIndex !== null && b.pageIndex !== null) return a.pageIndex - b.pageIndex;
                if (a.pageIndex !== null) return -1;
                if (b.pageIndex !== null) return 1;
                return 0;
              });
              return out;
            }""",
            [table_id, sorted(visited)],
        )
    except Exception:
        return []
    return [
        item for item in raw
        if _same_school_route(page.url, item.get("href", ""), code)
    ]


def _extract_school(
    page: Any,
    result: SchoolResult,
    max_pages: int,
    timeout_ms: int,
) -> None:
    detail_page_url = result.url
    target_url = detail_page_url
    _goto(page, detail_page_url, timeout_ms)
    if _visible_password(page):
        raise AuthenticationError("The portal requested a new sign-in while processing a school.")
    if not _is_detail_path(page.url, result.emis_code):
        # A navigation can complete while the previous document is still the
        # committed one (the response arrived but the browser has not swapped
        # it in yet). Retrying here is cheaper — and safer — than capturing
        # another school's tables under this EMIS code.
        for attempt in range(2):
            page.wait_for_timeout(1000 + 1000 * attempt)
            _goto(page, target_url, timeout_ms)
            if _is_detail_path(page.url, result.emis_code):
                break
    if not _is_detail_path(page.url, result.emis_code):
        raise ExtractionError(
            "The portal did not remain on the requested school detail page "
            f"(landed on {urlsplit(page.url).path or 'an unknown page'})."
        )

    try:
        result.page_title = page.title()
    except Exception:
        result.page_title = ""

    # A committed navigation returns before the body has finished streaming, so
    # the tables may simply not exist yet. Wait for one before capturing; if it
    # never appears this attempt fails and the caller retries the school. (A
    # live run captured nothing at all for all six schools before this.)
    if not _wait_for_tables(page, max(TABLE_READY_WAIT_MS, timeout_ms // 2)):
        raise ExtractionError(
            "The school detail page rendered no tables within the wait window."
        )

    table_map: dict[tuple[str, str, tuple[str, ...]], ExtractedTable] = {}
    _capture_tables(page, result, table_map, "initial page state")

    # Expand any default-view sections first; this also catches a control that
    # only appears after its parent section is opened.
    _expand_collapsed_sections(
        page, result, table_map, "default view", detail_page_url, timeout_ms=timeout_ms
    )

    # A *view* is one rendered state that can hide tables: the default view, or
    # one per tab. Each view is loaded completely when it is entered, so a tab is
    # never left half-captured merely because it was clicked last.
    views = _view_candidates(page, result.warnings)
    contexts: dict[str, dict[str, Any] | None] = {"default view": None}

    _load_view(
        page,
        result,
        table_map,
        "default view",
        detail_page_url,
        max_pages,
        timeout_ms,
    )

    for view in views:
        if view.get("active"):
            # Already on screen — the default view pass captured it. Clicking it
            # would be a no-op and would look like a failed activation.
            continue
        label, clicked = _activate_view(
            page, view, detail_page_url, result.emis_code, timeout_ms
        )
        if not clicked:
            # The tab's panel holds at least one table that was never captured.
            # Treating this as a mere warning shipped a 5-table export where the
            # portal showed 6 (2026-12-10 06:27), so it is a data gap.
            result.warnings.append(f"Could not activate or verify tab: {label}.")
            result.uncaptured_views.append(label)
            continue
        context = f"tab: {label}"
        contexts[context] = view
        _capture_tables(page, result, table_map, context)
        _expand_collapsed_sections(
            page, result, table_map, context, detail_page_url, timeout_ms=timeout_ms
        )
        _load_view(
            page, result, table_map, context, detail_page_url, max_pages, timeout_ms
        )

    # Second pass: a view that still holds an incomplete table is revisited and
    # finished. This is what keeps a table behind a tab from being left at page 1.
    for _ in range(len(contexts)):
        incomplete_views = {
            table.pager_view
            for table in table_map.values()
            if table.pager_view and not table.is_complete
        }
        target = next(
            (context for context in incomplete_views if context in contexts), None
        )
        if target is None:
            break
        view = contexts.pop(target)
        if view is None:  # default view is not reachable by clicking a tab
            continue
        _activate_view(page, view, detail_page_url, result.emis_code, timeout_ms)
        _load_view(
            page, result, table_map, target, detail_page_url, max_pages, timeout_ms
        )

    result.tables = sorted(
        table_map.values(), key=lambda item: (item.table_index, item.title.casefold())
    )
    _report_incomplete(result)
    if not result.tables:
        result.status = "no_tables"
    elif result.incomplete_tables or result.uncaptured_views:
        result.status = "incomplete"
    elif _has_capture_warnings(result.warnings):
        # Every table reached the portal's own row total, so the data is whole;
        # only a UI control could not be activated. Calling this ``ok`` hid real
        # portal drift, and calling it ``incomplete`` failed runs whose export
        # was actually complete. It is neither, so it has its own status.
        result.status = "unstable"
    else:
        result.status = "ok"
    if not result.tables:
        result.warnings.append("No HTML tables were found in the rendered school detail page.")


def extract_schools(
    base_url: str,
    emis_codes: list[str],
    *,
    delay_seconds: float = 1.5,
    headless: bool = False,
    timeout_seconds: int = 45,
    max_pages: int = 100,
    non_interactive: bool = False,
) -> list[SchoolResult]:
    """Log in once and collect tables for each requested EMIS detail page."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise ExtractionError(
            "Playwright is not installed. Run `pip install -r requirements.txt` and "
            "`python -m playwright install chromium`."
        ) from exc

    timeout_ms = timeout_seconds * 1000
    outcomes: list[SchoolResult] = []
    with sync_playwright() as playwright:
        browser = None
        context = None
        try:
            browser = playwright.chromium.launch(headless=headless)
            context = browser.new_context()
            blocked_note = _install_tracker_router(context, base_url)
            if blocked_note:
                print(f"Navigation hardening: {blocked_note}.", flush=True)
            page = context.new_page()
        except Exception as exc:
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            raise ExtractionError(
                "Could not start Chromium. Run `python -m playwright install chromium` "
                f"and check that its system dependencies are installed ({type(exc).__name__})."
            ) from exc

        page.set_default_timeout(min(timeout_ms, 10000))
        try:
            _ensure_authenticated(
                page,
                base_url,
                emis_codes[0],
                timeout_ms,
                non_interactive,
            )

            stop_reason = ""
            for index, code in enumerate(emis_codes):
                url = detail_url(base_url, code)
                result = SchoolResult(emis_code=code, url=url)
                if stop_reason:
                    result.status = "skipped"
                    result.error = stop_reason
                    outcomes.append(result)
                    continue

                if index and delay_seconds > 0:
                    time.sleep(delay_seconds)

                # One school's transient failure must not cost the whole run its
                # bundle. Retry just that school before recording an error, and
                # start each attempt from a clean page: a half-navigated page
                # is the most common reason a retry repeats the same failure.
                last_exc: Exception | None = None
                for attempt in range(SCHOOL_ATTEMPTS):
                    if attempt:
                        time.sleep(SCHOOL_RETRY_DELAY_SECONDS * attempt)
                        try:
                            page.goto("about:blank", timeout=min(timeout_ms, 10000))
                        except Exception:
                            pass
                        result.tables = []
                        result.warnings = []
                        result.uncaptured_views = []
                        # Record the retry on the result itself: it survives
                        # into run_manifest.json, so a recovered stall is
                        # visible instead of silently vanishing.
                        result.warnings.append(
                            f"Retried after attempt {attempt} failed "
                            f"({type(last_exc).__name__ if last_exc else 'unknown error'})."
                        )
                    try:
                        _extract_school(page, result, max_pages, timeout_ms)
                        last_exc = None
                        break
                    except AuthenticationError as exc:
                        if _visible_password(page):
                            # Sign-in genuinely lost: retrying cannot help, and
                            # the caller stops the whole run.
                            last_exc = exc
                            break
                        # Some portals bounce a session cookie once; the page
                        # came back as a redirect, not a login form. Re-entering
                        # the detail page is worth one more try.
                        last_exc = exc
                    except RateLimitedError as exc:
                        # Rate limiting only gets worse when retried.
                        last_exc = exc
                        break
                    except Exception as exc:
                        last_exc = exc

                if last_exc is None:
                    outcomes.append(result)
                    continue
                result.status = "error"
                if isinstance(last_exc, RateLimitedError):
                    result.error = str(last_exc)
                    stop_reason = "Stopped after the portal rate-limited the session."
                elif isinstance(last_exc, AuthenticationError):
                    result.error = str(last_exc)
                    stop_reason = "Stopped because the authenticated session was no longer available."
                else:
                    message = (
                        str(last_exc).splitlines()[0]
                        if str(last_exc)
                        else type(last_exc).__name__
                    )
                    result.error = f"{type(last_exc).__name__}: {message[:300]}"
                outcomes.append(result)
        finally:
            context.close()
            browser.close()

    return outcomes
