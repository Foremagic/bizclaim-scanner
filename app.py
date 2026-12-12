"""Unclaimed-money scanner (CA prototype). Stdlib server + DuckDB.
Run: python app.py  -> http://127.0.0.1:8808
Data: CA State Controller bulk file (>= $500 properties). Snapshot, not live status.
Always links to the official free claim site; never collects SSN/ID.
"""
import json, html, re, csv, os, time, duckdb
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DB = duckdb.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)),'ca.duckdb'), read_only=True)
OFFICIAL = 'https://claimit.ca.gov'

def norm_tokens(s):
    return [t for t in re.sub(r'[^A-Za-z0-9 ]', ' ', s.upper()).split() if len(t) > 1][:5]

def search(name, city='', zipc='', limit=50):
    toks = norm_tokens(name)
    if not toks:
        return []
    where, params = ["OWNER_STATE='CA'", "pend=0", "paid=0"], []
    for t in toks:
        where.append("upper(OWNER_NAME) LIKE ?"); params.append(f'%{t}%')
    if city.strip():
        where.append("upper(OWNER_CITY) LIKE ?"); params.append(f'%{city.strip().upper()}%')
    if zipc.strip():
        where.append("OWNER_ZIP LIKE ?"); params.append(f'{zipc.strip()[:5]}%')
    q = f"""SELECT PROPERTY_ID, OWNER_NAME, OWNER_CITY, OWNER_ZIP, PROPERTY_TYPE, bal,
                   HOLDER_NAME, is_bizish
            FROM p WHERE {' AND '.join(where)} AND bal>0
            ORDER BY bal DESC LIMIT {int(limit)}"""
    cols = ['property_id','owner','city','zip','type','balance','holder','business']
    return [dict(zip(cols, r)) for r in DB.execute(q, params).fetchall()]

PAGE = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Unclaimed Money Scanner (California)</title>
<style>body{{font:16px system-ui;max-width:860px;margin:2rem auto;padding:0 1rem;color:#111}}
input{{padding:.6rem;margin:.2rem;font-size:1rem}}button{{padding:.6rem 1rem;font-size:1rem}}
table{{border-collapse:collapse;width:100%;margin-top:1rem}}td,th{{border-bottom:1px solid #ddd;padding:.4rem;text-align:left;font-size:.9rem}}
.note{{background:#f4f7ff;border:1px solid #cdd8ff;padding:.7rem;margin:1rem 0;font-size:.85rem}}</style>
<h1>Is California holding money for you?</h1>
<form><input name=name placeholder="Name or business" value="{name}" required>
<input name=city placeholder="City (optional)" value="{city}">
<input name=zip placeholder="ZIP (optional)" value="{zip}" size=8>
<button>Scan</button></form>
<div class=note><b>You can claim this yourself, free, at <a href="{off}">claimit.ca.gov</a>.</b>
This tool shows possible matches from the State Controller's public file (snapshot, may be out of date).
We are not the State of California. Name matches are not proof of ownership. We never ask for your SSN here.</div>
{body}"""

def render(name='', city='', zipc=''):
    body = ''
    if name:
        rows = search(name, city, zipc)
        if not rows:
            body = '<p>No open matches in this snapshot. Also search the official site, which has newer data.</p>'
        else:
            tot = sum(r['balance'] for r in rows)
            trs = ''.join(
                f"<tr><td>{html.escape(r['owner'])}</td><td>{html.escape(r['city'] or '')} {html.escape(r['zip'] or '')}</td>"
                f"<td>{html.escape((r['type'] or '').split(':')[-1].strip().title())}</td>"
                f"<td>{html.escape(r['holder'] or '')}</td><td>${r['balance']:,.2f}</td>"
                f"<td><a href='{OFFICIAL}/search?propertyId={r['property_id']}'>{r['property_id']}</a></td></tr>"
                for r in rows)
            body = (f"<p><b>{len(rows)} possible match(es), about ${tot:,.0f} total.</b></p>"
                    f"<table><tr><th>Owner on record</th><th>Location</th><th>Type</th><th>Reported by</th><th>Amount</th><th>Property ID</th></tr>{trs}</table>")
    return PAGE.format(name=html.escape(name, True), city=html.escape(city, True),
                       zip=html.escape(zipc, True), off=OFFICIAL, body=body)


LEADS='leads.csv'
BIZ = """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>Does California owe your business money?</title>
<style>body{{font:16px system-ui;max-width:860px;margin:2rem auto;padding:0 1rem;color:#111;line-height:1.5}}
input,textarea{{padding:.6rem;margin:.2rem 0;font-size:1rem;width:100%;box-sizing:border-box}}button{{padding:.7rem 1.2rem;font-size:1rem}}
table{{border-collapse:collapse;width:100%;margin:1rem 0}}td,th{{border-bottom:1px solid #ddd;padding:.4rem;text-align:left;font-size:.9rem}}
.note{{background:#f4f7ff;border:1px solid #cdd8ff;padding:.8rem;margin:1rem 0;font-size:.88rem}}.card{{display:block;border:1px solid #ccc;padding:.7rem;margin:.5rem 0;border-radius:6px}}.card input{{width:auto;margin-right:.5rem}}.row{{display:flex;gap:.6rem}}</style>
<h1>Does California owe your business money?</h1>
<p>Businesses are owed refunds, deposits, uncashed checks and vendor payments that end up with the State Controller. Check your company name against the public record.</p>
<form action="/business"><div class=row><input name=name placeholder="Business legal name" value="{name}" required><input name=city placeholder="City (optional)" value="{city}"></div><button>Check my business</button></form>
<div class=note><b>You can claim this yourself, free, at <a href="{off}">claimit.ca.gov</a>.</b>
We are not the State of California. Results come from the Controller's public file (snapshot, may be out of date); a name match is not proof of ownership.</div>
{body}
{tiers}"""

TIERS=[('assist','Done-with-you',0.05,'We confirm the match, pre-fill your claim forms, and give you a notary and document checklist. You sign and mail the packet.'),
('managed','Done-for-you',0.08,'Everything in Done-with-you, plus we assemble your ownership-proof documents, track the claim, and answer any State request for more documents.'),
('sweep','Full business sweep',0.10,'Everything in Done-for-you, plus we search former names, DBAs and subsidiaries and claim every match we find.')]

def tiers_html(name, tot):
    cards=''
    for key,title,pct,desc in TIERS:
        ex=f'<br><small>On ${tot:,.0f} found, that is up to ${tot*pct:,.0f}, paid only after you receive the money.</small>' if tot else ''
        cards+=f"<label class=card><input type=radio name=tier value={key} {'checked' if key=='managed' else ''}><b>{title}: {int(pct*100)}%</b> of what the State pays you{ex}<br>{desc}</label>"
    return f'''<h2>Want help with the claim?</h2>
<p><b>Free option:</b> claim it yourself at <a href="{OFFICIAL}">claimit.ca.gov</a>. It costs nothing.</p>
<p>Or choose a service level. <b>You pay nothing until the State has approved and paid your claim.</b> The fee is a percentage of the amount you receive, and California law (CCP &sect;1582) caps all compensation at 10%. We can only sign an agreement after the property has been transferred to the State, and you receive a written disclosure of the property, its value, and the State's claim address before you sign. We never ask for your SSN on this site. Percentages are the maximum we would charge.</p>
<form method=post action="/lead"><input type=hidden name=total value="{tot:.0f}">{cards}
<input name=company placeholder="Business name" value="{html.escape(name,True)}" required>
<input name=email type=email placeholder="Work email" required>
<input name=phone placeholder="Phone (optional)">
<label><input type=checkbox name=alerts value=1 checked style="width:auto"> Email me if new matches for my business appear (free)</label>
<textarea name=note placeholder="Anything else (optional)" rows=2></textarea>
<button>Send me the written disclosure</button></form>'''

def render_biz(name='', city=''):
    body=''; tot=0
    if name:
        rows=[r for r in search(name, city) if r['business']]
        if not rows: body='<p>No open business matches in this snapshot. The official site may have newer records.</p>'
        else:
            tot=sum(r['balance'] for r in rows)
            trs=''.join(f"<tr><td>{html.escape(r['owner'])}</td><td>{html.escape(r['city'] or '')}</td><td>{html.escape((r['type'] or '').split(':')[-1].strip().title())}</td><td>{html.escape(r['holder'] or '')}</td><td>${r['balance']:,.2f}</td><td><a href='{OFFICIAL}/search?propertyId={r['property_id']}'>{r['property_id']}</a></td></tr>" for r in rows)
            body=f"<p><b>{len(rows)} possible match(es), about ${tot:,.0f}.</b></p><table><tr><th>Owner on record</th><th>City</th><th>Type</th><th>Reported by</th><th>Amount</th><th>ID</th></tr>{trs}</table>"
    return BIZ.format(name=html.escape(name,True), city=html.escape(city,True), off=OFFICIAL, body=body, tiers=tiers_html(name,tot))

def notify(form):
    import urllib.request
    topic=os.environ.get('NTFY_TOPIC')
    row=' | '.join(form.get(k,[''])[0][:120] for k in ('company','email','phone','tier','total'))
    print('LEAD', row, flush=True)
    if topic:
        try: urllib.request.urlopen(urllib.request.Request('https://ntfy.sh/'+topic, data=('New lead: '+row).encode()), timeout=5)
        except Exception as e: print('ntfy fail', e)

def save_lead(form):
    notify(form)
    new=not os.path.exists(LEADS)
    with open(LEADS,'a',newline='') as f:
        w=csv.writer(f)
        if new: w.writerow(['ts','company','email','phone','note','tier','total_found','alerts'])
        w.writerow([time.strftime('%F %T')]+[form.get(k,[''])[0][:300] for k in ('company','email','phone','note','tier','total','alerts')])

class H(BaseHTTPRequestHandler):
    def do_POST(self):
        n=int(self.headers.get('Content-Length',0)); form=parse_qs(self.rfile.read(min(n,5000)).decode())
        if urlparse(self.path).path=='/lead': save_lead(form)
        self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.end_headers()
        self.wfile.write(b'<p style="font:16px system-ui;margin:2rem">Thanks. We will email you the written disclosure. <a href="/business">Back</a></p>')
    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == '/business':
            data = render_biz(q.get('name',''), q.get('city','')).encode(); ct = 'text/html; charset=utf-8'
        elif u.path == '/api/search':
            data = json.dumps(search(q.get('name',''), q.get('city',''), q.get('zip',''))).encode(); ct = 'application/json'
        else:
            data = render(q.get('name',''), q.get('city',''), q.get('zip','')).encode(); ct = 'text/html; charset=utf-8'
        self.send_response(200); self.send_header('Content-Type', ct); self.end_headers(); self.wfile.write(data)
    def log_message(self, *a): pass

if __name__ == '__main__':
    print('http://127.0.0.1:8808')
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT','8808'))), H).serve_forever()
