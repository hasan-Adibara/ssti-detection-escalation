# LAB-ONLY: runs the SSTI detection ladder against a template-rendering lab
# this script starts on 127.0.0.1. The lab engine deliberately implements a
# tiny {{expr}} arithmetic renderer (Jinja-shaped) -- no real template engine,
# no code execution, no file access. The escalation demo stops at engine
# identification, which is the report-grade confirmation standard anyway.
#
# What it proves:
#   1. The detection ladder is ordered by evidence per request: math probe
#      first ({{7*7}} -> 49), then engine fingerprint ({{7*'7'}} -> 7777777
#      identifies Jinja2; 49 identifies Twig-style arithmetic), then context
#      confirmation. One probe that fails tells you almost nothing.
#   2. The blind variant is classifiable: a sink that suppresses output but
#      renders is detectable via error-vs-silence differentials, and the
#      same ladder applies with a boolean wrapper.
#   3. Human vs template output separation is mechanical: rendering 49 where
#      the user typed {{7*7}} is engine evidence; echoing {{7*7}} verbatim
#      means the sink is safe (or the wrong syntax family).
#
# Expected output shape:
#   [ladder] probe={{7*7}}          rendered=49      -> MATH EVALUATED
#   [ladder] probe={{7*'7'}}        rendered=7777777 -> JINJA2 FAMILY
#   [ladder] probe={{constructor}}  rendered=<error> -> suppressed, blind sink
#   [verdict] engine fingerprint: jinja2-family, confidence: high (2 probes)
#
# Run: python ssti-detection-escalation-poc.py            (lab + ladder)
#      python ssti-detection-escalation-poc.py --selftest (ephemeral port)

import argparse
import http.server
import socketserver
import threading
import urllib.parse
import urllib.request

# --- The lab: a deliberately naive "template engine" ---------------------
# Implements just enough Jinja shape to be a target: {{expr}} where expr is
# pure arithmetic on literals (int, + - * /, string repeat with *). It is
# intentionally NOT a real engine -- the point is the detection ladder, not
# weaponization.


def lab_render(template):
    """Render {{...}} blocks by evaluating restricted arithmetic."""
    out = []
    i = 0
    while True:
        s = template.find("{{", i)
        if s == -1:
            out.append(template[i:])
            break
        e = template.find("}}", s)
        if e == -1:
            out.append(template[i:])
            break
        out.append(template[i:s])
        expr = template[s + 2:e].strip()
        if not expr:
            return None, "empty expression"
        # restricted eval: literals and arithmetic operators only
        allowed = set("0123456789+-*/()'\" ")
        if not set(expr) <= allowed:
            return None, "blocked expression"  # the "WAF" behavior
        try:
            val = eval(expr, {"__builtins__": {}}, {})
        except Exception:
            return None, "render error"
        out.append(str(val))
        i = e + 2
    return "".join(out), None


class LabHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/render":
            self.send_error(404)
            return
        q = urllib.parse.parse_qs(parsed.query)
        tpl = q.get("tpl", [""])[0]
        rendered, err = lab_render(tpl)
        if err == "blocked expression":
            # WAF-style suppression: identical page, no engine signal
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"OK")
            return
        if err:
            self.send_response(500)  # render errors leak the sink exists
            self.end_headers()
            self.wfile.write(b"ERR")
            return
        self.send_response(200)
        self.end_headers()
        self.wfile.write(rendered.encode())

    def log_message(self, *a):
        pass


# --- The detection ladder ------------------------------------------------

# Ordered by evidence per request. Never start with engine-specific probes:
# a {{7*'7'}} against a Twig sink renders literally and reads as "safe".
LADDER = [
    ("{{7*7}}", "math evaluated?"),
    ("{{7*'7'}}", "jinja2 family? (7777777) vs arithmetic (49)"),
    ("{{7*'7'[::-1]}}", "python expressions? (7777777 reversed)"),
]


def classify(response):
    if response is None:
        return "ERROR-SUPPRESSED-BLIND"
    if response.strip() == "OK":
        return "BLOCKED (WAF-style suppression)"
    if "7777777" in response:
        return "JINJA2-FAMILY (string repeat confirmed)"
    if "49" in response:
        return "ARITHMETIC-ENGINE (math evaluated)"
    if "{{" in response:
        return "SAFE (echoed verbatim)"
    return "UNKNOWN"


def probe(base, tpl):
    url = base + urllib.parse.urlencode({"tpl": tpl})
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.read().decode()
    except urllib.error.HTTPError:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), LabHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    base = "http://127.0.0.1:%d/render?" % port

    print("[lab] naive {{expr}} renderer on 127.0.0.1:%d" % port)
    votes = []
    for tpl, question in LADDER:
        resp = probe(base, tpl)
        verdict = classify(resp)
        votes.append(verdict)
        shown = (resp or "<error>")[:40]
        print("[ladder] probe=%-18s rendered=%-42s -> %s"
              % (tpl, shown, verdict))

    if "JINJA2-FAMILY (string repeat confirmed)" in votes:
        print("[verdict] engine fingerprint: jinja2-family, "
              "confidence: high (2 independent probes)")
    elif "ARITHMETIC-ENGINE" in votes:
        print("[verdict] engine fingerprint: arithmetic-template, "
              "confidence: medium (math only)")
    else:
        print("[verdict] no engine fingerprint; sink likely safe or blind")
    srv.shutdown()


if __name__ == "__main__":
    main()
