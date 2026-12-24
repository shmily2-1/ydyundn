import base64, json, os, subprocess, sys, time, urllib.request

sys.stdout.reconfigure(encoding="utf-8")
import websocket

COOKIE = sys.argv[1]
PORT = 9333
BASE = "http://117.72.150.66:8088/"

ws_url = None
for _ in range(30):
    try:
        lst = json.load(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/list", timeout=2))
        for t in lst:
            if t.get("type") == "page":
                ws_url = t["webSocketDebuggerUrl"]
                break
        if ws_url:
            break
    except Exception:
        pass
    time.sleep(0.5)
assert ws_url, "no chrome page target"
ws = websocket.create_connection(ws_url, timeout=60, suppress_origin=True)
msg_id = 0
events = []

def cdp(method, params=None, timeout=30):
    global msg_id
    msg_id += 1
    mid = msg_id
    ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
    end = time.time() + timeout
    while time.time() < end:
        raw = ws.recv()
        m = json.loads(raw)
        if m.get("id") == mid:
            if "error" in m:
                raise RuntimeError(f"{method}: {m['error']}")
            return m.get("result", {})
        events.append(m)
    raise TimeoutError(method)

def ev(expr, timeout=30):
    r = cdp("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
    if "exceptionDetails" in r:
        return {"_exception": r["exceptionDetails"]}
    return r.get("result", {}).get("value")

cdp("Network.enable")
cdp("Page.enable")
cdp("Runtime.enable")
cdp("Log.enable")
cdp("Emulation.setDeviceMetricsOverride", {"width": 1440, "height": 1200, "deviceScaleFactor": 1, "mobile": False})
cdp("Network.setCookie", {"name": "ecloud_panel_session", "value": COOKIE, "url": "http://117.72.150.66:8088/", "path": "/"})
cdp("Page.navigate", {"url": BASE})
time.sleep(5)

info = ev("""JSON.stringify({
  title: document.title,
  loginHidden: document.querySelector('#loginView').hidden,
  appHidden: document.querySelector('#appView').hidden,
  bodyBg: getComputedStyle(document.body).backgroundColor,
  cardBg: document.querySelector('.card') ? getComputedStyle(document.querySelector('.card')).backgroundColor : null,
  cards: [...document.querySelectorAll('.mini-card')].map(c => ({
    text: c.innerText.replace(/\\n+/g, ' | '),
    hasSpec: !!c.querySelector('.spec-box'),
    hasOldActions: !!c.querySelector('[data-act=\"start-ka\"]'),
  }))
})""")
print("MAIN:", info)

shot = cdp("Page.captureScreenshot", {"format": "png"})
open("ui-v3-grid.png", "wb").write(base64.b64decode(shot["data"]))
print("saved ui-v3-grid.png")

# click first mini card -> detail modal
r = ev("""(() => { const c = document.querySelector('.mini-card'); if (!c) return 'no-card'; c.click(); return 'clicked'; })()""")
print("open detail:", r)
time.sleep(1.2)
detail = ev("""JSON.stringify({
  hidden: document.querySelector('#mDetail').hidden,
  title: document.querySelector('#detailTitle').innerText,
  bodyText: document.querySelector('#detailBody').innerText.replace(/\\n+/g, ' | ').slice(0, 900),
  btns: [...document.querySelectorAll('#detailBody [data-act]')].map(b => b.innerText),
  interval: (document.querySelector('#detailBody [data-role=\"interval\"]')||{}).value,
  hasSpec: !!document.querySelector('#detailBody .spec-box'),
})""")
print("DETAIL:", detail)
shot = cdp("Page.captureScreenshot", {"format": "png"})
open("ui-v3-detail.png", "wb").write(base64.b64decode(shot["data"]))
print("saved ui-v3-detail.png")

# open logs inside detail
ev("""(() => { const b = document.querySelector('#detailBody [data-act=\"logs\"]'); if (b) b.click(); return 1; })()""")
time.sleep(2.5)
log_state = ev("""(() => { const b = document.querySelector('#detailBody .logbox'); if (!b) return null;
  const cs = getComputedStyle(b);
  return JSON.stringify({sh: b.scrollHeight, ch: b.clientHeight, top: b.scrollTop, ov: cs.overflowY,
    scrollbarColor: cs.scrollbarColor, textLen: b.innerText.length}); })()""")
print("DETAIL LOG initial:", log_state)

ev("""(() => { const b = document.querySelector('#detailBody .logbox'); b.scrollTop = 0; b.dispatchEvent(new Event('scroll', {bubbles: true})); return b.scrollTop; })()""")
time.sleep(6)
print("DETAIL LOG after 6s stick-up:", ev("""(() => { const b = document.querySelector('#detailBody .logbox'); return JSON.stringify({top: b.scrollTop, sh: b.scrollHeight, ch: b.clientHeight}); })()"""))
ev("""(() => { const b = document.querySelector('#detailBody .logbox'); b.scrollTop = b.scrollHeight; b.dispatchEvent(new Event('scroll', {bubbles: true})); return b.scrollTop; })()""")
time.sleep(6)
print("DETAIL LOG after 6s stick-down:", ev("""(() => { const b = document.querySelector('#detailBody .logbox'); return JSON.stringify({top: b.scrollTop, sh: b.scrollHeight, ch: b.clientHeight, atBottom: b.scrollTop + b.clientHeight >= b.scrollHeight - 30}); })()"""))
shot = cdp("Page.captureScreenshot", {"format": "png"})
open("ui-v3-detail-logs.png", "wb").write(base64.b64decode(shot["data"]))
print("saved ui-v3-detail-logs.png")

# edit modal from detail
ev("""(() => { const b = document.querySelector('#detailBody [data-act=\"edit\"]'); if (b) b.click(); return 1; })()""")
time.sleep(0.8)
print("EDIT:", ev("""JSON.stringify({hidden: document.querySelector('#mEdit').hidden, iv: document.querySelector('#editInterval').value, label: document.querySelector('#mEdit').innerText.replace(/\\n+/g,' | ').slice(0,260)})"""))
ev("""(() => { const b = document.querySelector('#mEdit [data-close=\"mEdit\"]'); if (b) b.click(); return 1; })()""")
time.sleep(0.4)

# close detail via close button
ev("""(() => { const b = document.querySelector('#mDetail [data-close=\"mDetail\"]'); if (b) b.click(); return 1; })()""")
time.sleep(0.5)
print("after close:", ev("""JSON.stringify({hidden: document.querySelector('#mDetail').hidden, bodyEmpty: document.querySelector('#detailBody').innerHTML === ''})"""))

# notify modal check
ev("""(() => { document.querySelector('[data-global=\"notify\"]').click(); return 1; })()""")
time.sleep(1.2)
print("NOTIFY:", ev("""JSON.stringify({hidden: document.querySelector('#mNotify').hidden, title: document.querySelector('#mNotify h3').innerText, days: document.querySelector('#logRetentionDays').value, cleanup: document.querySelector('#logCleanupHint').textContent})"""))
shot = cdp("Page.captureScreenshot", {"format": "png"})
open("ui-v3-notify.png", "wb").write(base64.b64decode(shot["data"]))
ev("""(() => { const b = document.querySelector('#mNotify [data-close=\"mNotify\"]'); if (b) b.click(); return 1; })()""")

errs = []
for e in events:
    m = e.get("method")
    p = e.get("params", {})
    if m == "Runtime.exceptionThrown":
        errs.append(p.get("exceptionDetails", {}).get("text") or str(p)[:200])
    elif m == "Log.entryAdded" and p.get("entry", {}).get("level") == "error":
        errs.append(p["entry"].get("text", "")[:200])
    elif m == "Runtime.consoleAPICalled" and p.get("type") == "error":
        errs.append("console.error: " + json.dumps(p.get("args", []), ensure_ascii=False)[:200])
print("JS ERRORS:", errs)
ws.close()
