"""BizClaim Scanner: unclaimed-money funnel for businesses. Stdlib server + DuckDB.
Run: python app.py  -> http://127.0.0.1:8808
Live scan data: CA State Controller bulk file (snapshot). Other states: registry in states.json
(official search links, fee caps, licensing) because only CA publishes a full file with amounts.
Always links to the official free claim site; never collects SSN/ID.
"""
import json, html, re, csv, os, time, duckdb
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

HERE = os.path.dirname(os.path.abspath(__file__))
DB = duckdb.connect(os.path.join(HERE, 'ca.duckdb'), read_only=True)
OFFICIAL = 'https://claimit.ca.gov'
BRAND = 'Recover Cash'
OPERATOR = 'BaaSx Inc.'
SUPPORT = 'support@recovercash.org'
ADDRESS = '447 Sutter St, Ste 506 PMB 1151, San Francisco, CA 94108'
LEADS = os.path.join(HERE, 'leads.csv')
EVENTS = os.path.join(HERE, 'events.csv')
STATES = json.load(open(os.path.join(HERE, 'states.json')))['states']
BY_SLUG = {s['slug']: s for s in STATES}
esc = html.escape

# ---------- data ----------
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
    cols = ['property_id', 'owner', 'city', 'zip', 'type', 'balance', 'holder', 'business']
    return [dict(zip(cols, r)) for r in DB.cursor().execute(q, params).fetchall()]

_n, _t, _mx = DB.execute("select count(*),sum(bal),max(bal) from p where is_bizish and pend=0 and paid=0 and bal>0").fetchone()
STAT_N, STAT_TOT = int(_n), float(_t)

def money(x):
    return f'${x:,.0f}'

def big(x):
    return f'${x/1e9:.2f}B' if x >= 1e9 else (f'${x/1e6:.1f}M' if x >= 1e6 else money(x))

# ---------- offer ----------
TIERS = [('assist', 'Done-with-you', 0.05, 'We confirm the match and pre-fill your claim forms. You sign and mail the packet.'),
         ('managed', 'Done-for-you', 0.08, 'We also assemble your ownership-proof documents, track the claim and answer State requests.'),
         ('sweep', 'Full business sweep', 0.10, 'Everything in Done-for-you, plus we search former names, DBAs and subsidiaries and claim every match.')]

MONEY = [  # (type, title, who, deadline ISO or '', deadline label, url)
    ('Settlement', 'John Deere right-to-repair ($99M)', 'Farms/ag businesses that paid Deere or dealers for large-equipment repairs, Jan 2018 - May 2026.', '2026-12-31', 'Dec 31, 2026', 'https://DeereRepairSettlement.com'),
    ('Settlement', 'Visa/Mastercard nonbank ATM fees ($167.5M)', 'Anyone who paid a nonbank ATM surcharge (Oct 2007 - Aug 2026) and was not fully reimbursed. No documents needed.', '2027-02-10', 'Feb 10, 2027', 'https://www.dapeer.com/settlements-to-claim'),
    ('Grant', 'Business Oregon META tariff grant (up to $10,000)', 'Oregon importers that paid tariffs directly.', '2026-12-23', 'Dec 23, 2026', 'https://ueni.com/blog/usa-small-business-grants/'),
    ('Grant', 'Richmond, CA facade improvement (up to $15,000)', 'Small businesses in Richmond, CA. Oversubscribed; waiting list.', '2026-12-31', 'Dec 31, 2026', 'https://ueni.com/blog/usa-small-business-grants/'),
    ('Grant', 'DOE SBIR/STTR Fall 2026 Phase I', 'US for-profit small businesses doing R&D. 25 topics, $200M+ across phases.', '2026-12-16', 'Pitch due Dec 16, 2026', 'https://www.grantsnap.pro/blog/us-startup-grants-open-now'),
    ('Grant', 'Private small-business grants ($1,000 - $5,000)', 'Several rolling/quarterly programs; check each funder for eligibility.', '2026-12-31', 'Mostly Dec 31, 2026', 'https://ueni.com/blog/usa-small-business-grants/'),
    ('Tax credit', 'R&D credit with payroll-tax offset (up to $500,000)', 'Qualified small businesses doing product, software or process development. Claimable even with no income tax owed.', '', 'Amend within 3 years of filing', 'https://www.irs.gov/credits-deductions/businesses'),
    ('Tax credit', 'Fuel tax credit (Form 4136)', 'Businesses and farms using fuel off-highway or for other exempt uses.', '', 'Per IRS filing rules', 'https://www.irs.gov/credits-deductions/businesses'),
]

FAQ = [
    ('Why would I pay you if I can claim it for free?', 'You do not have to. The State process is free and we link to it everywhere. Businesses hire us when they lack the time to prove ownership, chase documents and answer State follow-ups. If you would rather do it yourself, do.'),
    ('Is this a scam? Are you the State?', 'We are a private company, not the State of California. We never ask for your SSN or bank login here. California law (CCP section 1582) caps all compensation at 10%, requires a written agreement you sign, and does not allow any fee until the State has approved and paid your claim.'),
    ('What if a match is not actually my company?', 'Name matches are not proof of ownership. We check each match against the holder, address and property type before you sign anything. You only owe a fee on money the State actually pays you.'),
    ('What do you need from me?', 'A work email to start. For a claim, the State needs proof the business owns the property (for example a former-name or merger document, or a copy of the uncashed check). We tell you exactly which documents apply to your match.'),
    ('How long does it take?', 'The State sets the review time, not us. We track the claim and keep you updated until it is paid or denied.'),
    ('What about other states?', 'Only California publishes a full public file with amounts, so the instant scan covers California. For every other state we show the official free search, the legal fee cap and the licensing rules. See the state list on this page.'),
]

# ---------- layout ----------
CSS = """
:root{--navy:#0b1b2b;--navy2:#12304a;--green:#22c55e;--green2:#15a34a;--ink:#0f172a;--muted:#5b6b7c;--line:#e3e8ee;--bg:#f6f8fb;--warn:#fff7e6}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;font:16px/1.55 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif;color:var(--ink);background:var(--bg)}
a{color:#0a58ca}.wrap{max-width:1040px;margin:0 auto;padding:0 20px}
nav{background:var(--navy);color:#fff}nav .wrap{display:flex;justify-content:space-between;align-items:center;height:60px}
nav a{color:#cfe0f1;text-decoration:none;font-size:.92rem;margin-left:18px}nav .brand{color:#fff;font-weight:800;font-size:1.15rem;margin:0;letter-spacing:-.3px}
nav .brand b{color:var(--green)}
.hero{background:radial-gradient(1200px 500px at 70% -10%,#1d4a73 0,var(--navy) 60%);color:#fff;padding:56px 0 44px}
.hero h1{font-size:clamp(2rem,5vw,3.2rem);line-height:1.08;margin:0 0 14px;letter-spacing:-1px;max-width:760px}
.hero h1 em{font-style:normal;color:var(--green)}
.hero p.sub{font-size:1.15rem;color:#c7d8ea;max-width:660px;margin:0 0 26px}
.scan{display:flex;gap:10px;flex-wrap:wrap;max-width:780px}
.scan input{flex:1 1 260px;padding:16px 18px;font-size:1.1rem;border:2px solid transparent;border-radius:12px;outline:0}
.scan input.city{flex:0 1 170px}.scan input:focus{border-color:var(--green)}
.btn{display:inline-block;background:var(--green);color:#04230f;font-weight:800;font-size:1.1rem;padding:16px 26px;border:0;border-radius:12px;cursor:pointer;text-decoration:none}
.btn:hover{background:#4ade80}.btn.dark{background:var(--navy);color:#fff}.btn.ghost{background:transparent;color:var(--navy);border:2px solid var(--navy)}
.micro{color:#9db4cb;font-size:.88rem;margin-top:12px}
.stats{display:flex;gap:34px;flex-wrap:wrap;margin-top:34px;padding-top:22px;border-top:1px solid #ffffff22}
.stats div b{display:block;font-size:1.7rem;color:#fff;letter-spacing:-.5px}.stats div span{color:#9db4cb;font-size:.85rem}
section{padding:40px 0}section h2{font-size:1.7rem;letter-spacing:-.5px;margin:0 0 6px}.lead{color:var(--muted);margin:0 0 22px}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:20px}
.result-head{display:flex;justify-content:space-between;align-items:flex-end;flex-wrap:wrap;gap:8px;margin-bottom:14px}
.total{font-size:2.4rem;font-weight:800;color:var(--green2);letter-spacing:-1px;line-height:1}
.m{display:grid;grid-template-columns:1fr auto;gap:2px 16px;padding:14px 0;border-top:1px solid var(--line)}
.m:first-of-type{border-top:0}.m .o{font-weight:700}.m .a{font-weight:800;font-size:1.15rem;text-align:right}
.m .meta{color:var(--muted);font-size:.86rem;grid-column:1/2}.m .id{font-size:.82rem;text-align:right}
.note{background:#eef4ff;border:1px solid #cddcff;border-radius:10px;padding:12px 14px;font-size:.88rem;margin:14px 0}
.warn{background:var(--warn);border-color:#f3d89b}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}
.steps .card b.n{display:inline-grid;place-items:center;width:30px;height:30px;border-radius:50%;background:var(--navy);color:#fff;margin-bottom:8px}
.offer{background:linear-gradient(180deg,#fff,#f1fbf4);border:2px solid var(--green);border-radius:16px;padding:26px}
.offer h2{margin-bottom:4px}.stack{list-style:none;padding:0;margin:14px 0}.stack li{padding:6px 0 6px 28px;position:relative}
.stack li:before{content:"\\2713";position:absolute;left:0;color:var(--green2);font-weight:900}
.guar{background:var(--navy);color:#fff;border-radius:12px;padding:14px 16px;margin:16px 0;font-size:.95rem}.guar b{color:var(--green)}
.tiers{display:grid;grid-template-columns:repeat(auto-fit,minmax(230px,1fr));gap:12px;margin:16px 0}
.tier{position:relative;display:block;background:#fff;border:2px solid var(--line);border-radius:12px;padding:16px;cursor:pointer}
.tier input{position:absolute;opacity:0}.tier:has(input:checked){border-color:var(--green2);box-shadow:0 0 0 3px #22c55e33}
.tier b{font-size:1.05rem}.tier .pct{font-size:1.9rem;font-weight:800;display:block;letter-spacing:-1px}.tier small{color:var(--muted);display:block;margin-top:4px}
.tier .rec{position:absolute;top:-11px;right:12px;background:var(--green);color:#04230f;font-size:.72rem;font-weight:800;padding:2px 10px;border-radius:99px}
.lf{display:flex;gap:10px;flex-wrap:wrap}.lf input{flex:1 1 220px;padding:14px;font-size:1rem;border:1px solid #c5cfda;border-radius:10px}
.money{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px}
.money .card h3{font-size:1rem;margin:6px 0}.money .card p{font-size:.88rem;color:var(--muted);margin:0 0 8px}
.tag{display:inline-block;font-size:.7rem;font-weight:800;text-transform:uppercase;letter-spacing:.5px;padding:2px 8px;border-radius:6px;background:#e8eef6;color:#2b4a68}
.tag.hot{background:#ffe4e4;color:#b42318}.dl{font-size:.85rem;font-weight:700}
.chips{display:flex;flex-wrap:wrap;gap:8px}.chips a{background:#fff;border:1px solid var(--line);border-radius:99px;padding:6px 14px;font-size:.88rem;text-decoration:none;color:var(--ink)}
.chips a:hover{border-color:var(--green2)}.chips a.live{background:var(--green);border-color:var(--green);font-weight:800;color:#04230f}
details{background:#fff;border:1px solid var(--line);border-radius:12px;padding:14px 18px;margin:8px 0}summary{cursor:pointer;font-weight:700}details p{margin:10px 0 0;color:#2c3a49}
table.k{border-collapse:collapse;width:100%}table.k td{padding:10px 8px;border-top:1px solid var(--line);vertical-align:top;font-size:.93rem}table.k td:first-child{width:34%;font-weight:700;color:#2b3b4d}
footer{background:var(--navy);color:#9db4cb;padding:30px 0;font-size:.84rem}footer a{color:#cfe0f1}
.badge{display:inline-block;padding:3px 10px;border-radius:99px;font-size:.78rem;font-weight:800}.b-live{background:#d7f7e1;color:#0e6b32}.b-link{background:#e6eefb;color:#1b4a8a}.b-lic{background:#fff0d6;color:#8a5200}
@media(max-width:560px){.hero{padding:36px 0 28px}.m{grid-template-columns:1fr}.m .a,.m .id{text-align:left}.btn{width:100%}}
"""

ATTR_JS = "<script>(function(){try{var p=new URLSearchParams(location.search),k='rc_utm';if(p.get('utm_source')){localStorage.setItem(k,p.get('utm_source')+':'+(p.get('utm_campaign')||''))}var v=localStorage.getItem(k);if(!v)return;document.querySelectorAll('input[name=source]').forEach(function(i){i.value=i.value+'|'+v})}catch(e){}})()</script>"

def layout(title, desc, body, path='/', jsonld=''):
    return f"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta name="google-site-verification" content="8MZnTkLcOZrNdPeiiJmsBdI98dj32RYn-lLGYWZEy70"><title>{esc(title)}</title><meta name=description content="{esc(desc,True)}">
<meta property=og:title content="{esc(title,True)}"><meta property=og:description content="{esc(desc,True)}"><meta property=og:type content=website>
<link rel=canonical href="https://claim.recovercash.org{esc(path,True)}"><meta property=og:url content="https://claim.recovercash.org{esc(path,True)}"><meta property=og:image content="https://claim.recovercash.org/og.png"><meta name=twitter:card content=summary_large_image><meta property=og:site_name content="Recover Cash">{jsonld}<style>{CSS}</style>
<nav><div class=wrap><a class=brand href="/">{BRAND}<b>.</b></a><div><a href="/recover">All-in-one screen</a><a href="/guides">Guides</a><a href="/#how">How it works</a><a href="/states">All states</a><a href="/#faq">FAQ</a></div></div></nav>
{body.replace('<input type=hidden name=source','<input name=website value="" style="position:absolute;left:-9999px" tabindex=-1 autocomplete=off aria-hidden=true><input type=hidden name=source')}
<footer><div class=wrap><p><b>{BRAND} is operated by {OPERATOR} It is a private company, not the State of California or any state agency.</b> Contact: {SUPPORT}. <a href="/guides">Guides</a> &middot; <a href="/cities">Cities</a> &middot; <a href="/companies">Largest balances</a> &middot; <a href="/privacy">Privacy</a> &middot; <a href="/terms">Terms</a>. Mailing address: {ADDRESS}. Searching and claiming unclaimed property through the official state program is free. Match data comes from the California State Controller's public file (snapshot, may be out of date); a name match is not proof of ownership. We never ask for your SSN or bank login on this site. California fee rules: CCP &sect;1582 (10% cap, no fee before the State pays, written agreement signed by the claimant). State rules and program listings were compiled from public sources in December 2026 and change; confirm with the official source before acting. This is not legal or tax advice.</p></div></footer>
{ATTR_JS}</html>"""


def legal_page(kind):
    if kind == 'privacy':
        t = 'Privacy Policy'
        b = f"""<h2>Privacy Policy</h2><p>{BRAND} is operated by {OPERATOR}, a private company. We are not the State of California or any state agency.</p>
<h3>What we collect</h3><p>Only what you type: your name, work email, company name, and your agreement to our terms. If you scan a letter QR code we also log which letter code was scanned, and basic page-visit events. We never ask for a Social Security number, bank login, or payment details.</p>
<h3>How we use it</h3><p>To check which unclaimed property is listed under your company in public State Controller records, to email you the written agreement, and to prepare and file a claim if you sign. We do not sell your information.</p>
<h3>Sharing</h3><p>We share information with the State Controller only as needed to file a claim you authorized, and with email and hosting providers that process it for us.</p>
<h3>Your choices</h3><p>Email {SUPPORT} to see, correct or delete your information, or to stop all contact. We honor opt-outs promptly.</p>"""
    else:
        t = 'Terms of Service'
        b = f"""<h2>Terms of Service</h2><p>{BRAND} is operated by {OPERATOR}. We are a private company and are not affiliated with the State of California.</p>
<h3>Free to do yourself</h3><p>You can search and claim unclaimed property directly and free at <a href="{OFFICIAL}">{OFFICIAL}</a>. We offer a service that does the work for you.</p>
<h3>Fee</h3><p>You pay nothing unless the State pays you. If it does, our fee is the percentage stated in your written agreement (never more than the 10% cap in California Code of Civil Procedure section 1582), calculated on the amount the State actually pays. The fee is due only after payment is received.</p>
<h3>Agreement</h3><p>A claim is filed only after you receive and sign a written agreement listing the properties. Scanning a code or submitting the short form does not create a fee obligation.</p>
<h3>No guarantee</h3><p>The State decides each claim. Listed amounts come from public records and are not a guarantee of payment.</p>
<h3>Contact</h3><p>{SUPPORT} &middot; {ADDRESS}</p>"""
    return layout(t + ' | ' + BRAND, t + ' for ' + BRAND, '<div class=wrap style="padding:40px 20px;max-width:760px">' + b + '</div>', '/' + kind)

def faq_jsonld():
    return '<script type="application/ld+json">' + json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in FAQ]}) + '</script>'

# ---------- sections ----------
def tiers_html(tot):
    out = ''
    for key, title, pct, desc in TIERS:
        ex = f'<small>On {money(tot)} found: up to {money(tot*pct)}, only after the State pays you.</small>' if tot else '<small>Of what the State pays you. Nothing before.</small>'
        rec = '<span class=rec>MOST CHOSEN</span>' if key == 'managed' else ''
        out += f"<label class=tier>{rec}<input type=radio name=tier value={key} {'checked' if key=='managed' else ''}><b>{title}</b><span class=pct>{int(pct*100)}%</span>{desc}{ex}</label>"
    return out

def offer_html(name, tot, n):
    head = (f"We found {n} possible match{'es' if n != 1 else ''}. Want us to claim {'them' if n != 1 else 'it'}?" if n else
            "No match yet? Let us run the full sweep.")
    sub = ("We check the match, prepare the claim and chase the State. You pay nothing unless the State pays you." if n else
           "Money is often listed under a former name, DBA, merger or subsidiary. We search all of them and claim anything we find, free unless the State pays you.")
    return f"""<section id=claim><div class=wrap><div class=offer><h2>{head}</h2><p class=lead>{sub}</p>
<ul class=stack><li><b>Match check</b>: we confirm it is really yours before you sign anything</li><li><b>Claim packet</b>: forms pre-filled, notary and document checklist</li>
<li><b>Proof of ownership</b>: we tell you exactly which documents the Controller wants</li><li><b>Tracking</b>: we follow the claim and answer State follow-ups</li><li><b>Name sweep</b>: former names, DBAs, subsidiaries</li></ul>
<div class=guar><b>$0 unless the State pays you.</b> No retainer, no upfront fee. The fee is a percentage of the amount you receive, capped at 10% by California law, and we can only sign an agreement after the property is with the State. You will get the written disclosure of the property, its value and the State's claim address before you sign.</div>
<form method=post action="/lead"><input type=hidden name=total value="{tot:.0f}"><input type=hidden name=source value="scan"><div class=tiers>{tiers_html(tot)}</div>
<div class=lf><input name=company placeholder="Business name" value="{esc(name,True)}" required><input name=email type=email placeholder="Work email" required autocomplete=email><button class=btn>Send me my claim plan</button></div>
<p class=micro style="color:var(--muted)">Prefer to do it yourself? It is free at <a href="{OFFICIAL}">claimit.ca.gov</a>. Percentages are the maximum we would charge.</p></form></div></div></section>"""

def results_html(name, city):
    rows = [r for r in search(name, city) if r['business']]
    track('scan', f'{name[:80]}|{len(rows)}|{sum(r["balance"] for r in rows):.0f}')
    tot = sum(r['balance'] for r in rows)
    if not rows:
        res = f"""<section id=results><div class=wrap><div class=card><h2>No open business matches for &ldquo;{esc(name)}&rdquo;</h2>
<p>This snapshot may be out of date, and money is often filed under a former name or DBA. Try a shorter name (drop &ldquo;Inc&rdquo; or &ldquo;LLC&rdquo;), or add a city.</p>
<p>The official site has newer records: <a href="{OFFICIAL}">claimit.ca.gov</a>.</p></div></div></section>"""
    else:
        items = ''.join(
            f"<div class=m><div class=o>{esc(r['owner'])}</div><div class=a>{money(r['balance'])}</div>"
            f"<div class=meta>{esc((r['type'] or '').split(':')[-1].strip().title())} &middot; reported by {esc(r['holder'] or 'unknown')} &middot; {esc(r['city'] or '')}</div>"
            f"<div class=id><a href='{OFFICIAL}/search?propertyId={r['property_id']}' rel=nofollow>ID {r['property_id']}</a></div></div>" for r in rows)
        res = f"""<section id=results><div class=wrap><div class=card><div class=result-head><div><div class=micro style="color:var(--muted);margin:0">California is holding</div><div class=total>{money(tot)}</div></div>
<div><b>{len(rows)} possible match{'es' if len(rows)!=1 else ''}</b> for &ldquo;{esc(name)}&rdquo;</div></div>{items}
<div class="note warn">Name matches are not proof of ownership. The amount is the balance on the State's public file and may include property already claimed since the snapshot.</div></div></div></section>"""
    return res + offer_html(name, tot, len(rows))

def money_html():
    today = date.today(); cards = ''
    items = []
    for typ, t, who, iso, label, url in MONEY:
        if iso:
            d = (date.fromisoformat(iso) - today).days
            if d < 0: continue
        else:
            d = None
        items.append((d if d is not None else 9999, typ, t, who, label, url))
    for d, typ, t, who, label, url in sorted(items):
        hot = f"<span class='tag hot'>{d} days left</span>" if d <= 30 else ''
        cards += f"<div class=card><span class=tag>{esc(typ)}</span> {hot}<h3><a href='{esc(url,True)}' rel='nofollow noopener' target=_blank>{esc(t)}</a></h3><p>{esc(who)}</p><div class=dl>Deadline: {esc(label)}</div></div>"
    return f"""<section id=more><div class=wrap><h2>More money your business may be owed</h2><p class=lead>Open settlements, grants and tax credits. Free to apply for directly; sorted by deadline.</p><div class=money>{cards}</div>
<div class=note>Compiled Dec 11, 2026 from public sources, not the programs themselves. Deadlines and eligibility change; confirm on the official site. We are not affiliated with these programs. Tax credits: ask your tax preparer.</div>
<form method=post action="/lead" class=lf style="margin-top:14px"><input type=hidden name=source value="alerts"><input type=hidden name=tier value=""><input name=company placeholder="Business name (optional)"><input name=email type=email placeholder="Work email" required><button class="btn dark">Email me new money alerts</button></form></div></section>"""

def states_chips(current=''):
    c = ''
    for s in STATES:
        cls = 'live' if s['status'] == 'live' else ''
        c += f"<a class={cls} href='/state/{s['slug']}'>{esc(s['name'])}{' (instant scan)' if cls else ''}</a>"
    return f"<div class=chips>{c}</div>"

def home(name='', city=''):
    body = f"""<div class=hero><div class=wrap><h1>Is the State holding <em>money that belongs to your business?</em></h1>
<p class=sub>Forgotten refunds, vendor checks, deposits and overpayments end up with the State. Type your company name and see matches in seconds. No signup, no SSN.</p>
<form class=scan action="/#results"><input name=name placeholder="Your business legal name" value="{esc(name,True)}" required autofocus><input class=city name=city placeholder="City (optional)" value="{esc(city,True)}"><button class=btn onclick="this.textContent='Scanning...'">Scan free</button></form>
<div class=micro>Free &middot; takes about 10 seconds &middot; claiming yourself is always free</div><div class=micro style="margin-top:10px">Not just unclaimed property: <a href="/recover" style="color:#fff;font-weight:700">screen for every type of recoverable money &rarr;</a></div>
<div class=stats><div><b>{STAT_N:,}</b><span>open California business accounts</span></div><div><b>{big(STAT_TOT)}</b><span>held for businesses in California alone</span></div><div><b>$0</b><span>unless the State pays you</span></div></div></div></div>"""
    if name:
        body += results_html(name, city)
    body += f"""<section id=how><div class=wrap><h2>How it works</h2><p class=lead>You do almost nothing.</p><div class=steps>
<div class=card><b class=n>1</b><h3>Scan</h3>Enter your business name. We search the State Controller's public file of {STAT_N:,} open business accounts.</div>
<div class=card><b class=n>2</b><h3>We prepare the claim</h3>We confirm the match, pre-fill the forms and tell you which proof the State needs.</div>
<div class=card><b class=n>3</b><h3>State pays, then you pay us</h3>The State sends the money to you. Our fee is a capped percentage, due only after you receive it.</div></div></div></section>"""
    body += money_html()
    body += f"""<section id=states><div class=wrap><h2>Not in California? Every state, in one place.</h2><p class=lead>Only California publishes a full public file with amounts, so the instant scan is California-only. Every other state page has the official free search, the legal finder-fee cap and the licensing rules.</p>{states_chips()}</div></section>"""
    body += '<section id=faq><div class=wrap><h2>Questions</h2>' + ''.join(f'<details><summary>{esc(q)}</summary><p>{esc(a)}</p></details>' for q, a in FAQ) + '</div></section>'
    title = f'{BRAND}: Find Unclaimed Money Owed to Your Business (Free Scan)'
    desc = f'California holds {big(STAT_TOT)} in unclaimed business property. Free 10-second scan of your company name. Pay nothing unless the State pays you.'
    return layout(title, desc, body, '/', faq_jsonld())

def states_index():
    live = [s for s in STATES if s['status'] == 'live']
    rows = ''.join(f"<tr><td><a href='/state/{s['slug']}'>{esc(s['name'])}</a></td><td>{esc(s['cap_short'])}</td><td>{esc(s['data']['kind'].replace('_',' '))}</td><td><span class='badge {badge_cls(s)}'>{badge_txt(s)}</span></td></tr>" for s in STATES)
    body = f"""<div class=hero><div class=wrap><h1>Unclaimed property rules for businesses, <em>all 50 states + DC</em></h1><p class=sub>Official search link, finder-fee cap and licensing for every state.</p></div></div>
<section><div class=wrap><div class=card><table class=k><tr><td>State</td><td>Fee cap</td><td>Public data</td><td>Our status</td></tr>{rows}</table></div>
<div class="note">* = cap has conditions; see the state page. Compiled from public sources in Dec 2026 and may be out of date.</div></div></section>"""
    return layout(f'Unclaimed Property by State: Fee Caps, Licensing, Official Search | {BRAND}', 'Official free search link, finder-fee cap and licensing rules for unclaimed property in every US state.', body, '/states')

def badge_cls(s): return {'live': 'b-live', 'search_link': 'b-link', 'license_required': 'b-lic'}[s['status']]
def badge_txt(s): return {'live': 'Instant scan', 'search_link': 'Official search link', 'license_required': 'License required'}[s['status']]

def state_page(s):
    track('state', s['code'])
    if s['status'] == 'live':
        return home()
    why = {'search_link': f"Only California publishes a full public file with amounts, so we cannot instantly scan {s['name']} yet. Use the official free search below; you can also leave your email and we will send {s['name']}-specific claim steps.",
           'license_required': f"Finder services in {s['name']} require a license or registration ({s['license']}). We do not offer paid claim services in {s['name']} right now. The official search is free, and you can leave your email for the free {s['name']} claim steps."}[s['status']]
    body = f"""<div class=hero><div class=wrap><span class='badge {badge_cls(s)}'>{badge_txt(s)}</span><h1 style="margin-top:12px">Unclaimed property for businesses in <em>{esc(s['name'])}</em></h1>
<p class=sub>{esc(why)}</p><a class=btn href="{esc(s['portal'],True)}" rel="nofollow noopener" target=_blank>Search {esc(s['name'])} free (official)</a></div></div>
<section><div class=wrap><div class=card><table class=k>
<tr><td>Finder fee cap</td><td>{esc(s['cap_short'])} &mdash; {esc(s['fee_cap'])}</td></tr>
<tr><td>Are finders allowed?</td><td>{esc(s['finder_rule'] or 'Not stated in sources checked.')}</td></tr>
<tr><td>Licensing</td><td>{esc(s['license'])}</td></tr>
<tr><td>Contract rules</td><td>{esc(s['contract_rule'] or 'Not stated in sources checked.')}</td></tr>
<tr><td>Public data file</td><td>{esc(s['data']['note'])}</td></tr>
<tr><td>Law</td><td>{esc(s['law'] or 'See state treasurer or comptroller site.')}</td></tr></table></div>
<div class=note>Compiled from public sources in December 2026 and may be out of date or incomplete. Confirm with the official program. Not legal advice.</div></div></section>
<section><div class=wrap><div class=offer><h2>Get the free {esc(s['name'])} claim steps</h2><p class=lead>Tell us your business and we will email what {esc(s['name'])} needs as proof of ownership and how to file. Free.</p>
<form method=post action="/lead" class=lf><input type=hidden name=source value="state:{s['code']}"><input type=hidden name=tier value=""><input name=company placeholder="Business name" required><input name=email type=email placeholder="Work email" required><button class=btn>Email me the steps</button></form></div></div></section>
<section><div class=wrap><h2>Operate in California too?</h2><p class=lead>We can scan California instantly.</p><a class="btn dark" href="/">Scan California free</a></div></section>"""
    return layout(f"Unclaimed Property for Businesses in {s['name']}: Fee Cap, Licensing, Official Search | {BRAND}",
                  f"{s['name']} unclaimed property for businesses: official free search, finder-fee cap ({s['cap_short']}) and licensing rules.", body, f"/state/{s['slug']}")

def thanks(email, source):
    body = f"""<div class=hero><div class=wrap><h1>Got it. <em>Check your inbox.</em></h1><p class=sub>We will email {esc(email)} with your match report and next steps. Nothing is owed and nothing is signed until you receive a written disclosure and agree.</p></div></div>
<section><div class=wrap><div class=card><h2>Want it faster? Add a phone number.</h2><p class=lead>Optional. Tell us anything that helps (former names, DBAs, subsidiaries).</p>
<form method=post action="/lead/more"><input type=hidden name=email value="{esc(email,True)}"><div class=lf><input name=phone placeholder="Phone (optional)"><input name=note placeholder="Former names / DBAs / notes"><button class="btn dark">Add details</button></div></form></div>
<p><a href="/">Back to the scanner</a></p></div></section>"""
    return layout(f'Thanks | {BRAND}', 'Thanks', body, '/thanks')

# ---------- storage ----------
def track(kind, detail=''):
    try:
        new = not os.path.exists(EVENTS)
        with open(EVENTS, 'a', newline='') as f:
            w = csv.writer(f)
            if new: w.writerow(['ts', 'type', 'detail'])
            w.writerow([time.strftime('%F %T'), kind, detail[:200]])
    except Exception as e:
        print('track fail', e, flush=True)

def notify(form):
    import urllib.request
    topic = os.environ.get('NTFY_TOPIC')
    row = ' | '.join(form.get(k, [''])[0][:120] for k in ('source', 'company', 'email', 'phone', 'tier', 'total'))
    print('LEAD', row, flush=True)
    if topic:
        try: urllib.request.urlopen(urllib.request.Request('https://ntfy.sh/' + topic, data=('New lead: ' + row).encode()), timeout=5)
        except Exception as e: print('ntfy fail', e)

COLS = ['company', 'email', 'phone', 'note', 'tier', 'total', 'source', 'contact', 'title']
def save_lead(form):
    notify(form)
    new = not os.path.exists(LEADS)
    with open(LEADS, 'a', newline='') as f:
        w = csv.writer(f)
        if new: w.writerow(['ts'] + COLS)
        w.writerow([time.strftime('%F %T')] + [form.get(k, [''])[0][:300] for k in COLS])
    track('lead', form.get('source', [''])[0])

EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


# ---------- mail ----------
import threading, urllib.request, urllib.error
def _env(k):
    v = os.environ.get(k)
    if v: return v
    try:
        for l in open(os.path.expanduser('~/.hermes/secrets/resend.env')):
            if '=' in l and l.split('=', 1)[0].strip() == k: return l.split('=', 1)[1].strip().strip('"')
    except Exception: pass
    return ''
_replied, _sent_today = {}, [0, '']
DAILY_CAP = 150

def send_mail(to, subject, text, reply_to=None):
    key, frm = _env('RESEND_API_KEY'), _env('FROM_ADDR')
    if not key or not frm or os.environ.get('MAIL_DRY'):
        print('MAIL(dry)', to, subject, flush=True); return 'dry'
    today = time.strftime('%F')
    if _sent_today[1] != today: _sent_today[0], _sent_today[1] = 0, today
    if _sent_today[0] >= DAILY_CAP:
        print('MAIL cap hit', flush=True); return 'cap'
    _sent_today[0] += 1
    body = {'from': frm, 'to': [to], 'reply_to': reply_to or SUPPORT, 'subject': subject, 'text': text,
            'headers': {'List-Unsubscribe': f'<mailto:{SUPPORT}?subject=unsubscribe>'}}
    req = urllib.request.Request('https://api.resend.com/emails', json.dumps(body).encode(),
        {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json', 'User-Agent': 'recovercash-claim/1.0'})
    try:
        return urllib.request.urlopen(req, timeout=20).read().decode()
    except urllib.error.HTTPError as e:
        print('MAIL fail', e.code, e.read().decode()[:200], flush=True)
    except Exception as e:
        print('MAIL fail', e, flush=True)

BASE = 'https://claim.recovercash.org'
TIER_PCT = {k: p for k, _, p, _ in TIERS}

def _label(t):
    return (t or '').split(':')[-1].replace('Non Standard NAUPA Code for -', '').strip().title() or 'Account'

def match_rows(company):
    return [r for r in search(company) if r['business']]

def match_report(company):
    rows = match_rows(company)[:10]
    if not rows: return 0, 0.0, 'No open California business accounts matched that exact name in our snapshot.'
    tot = sum(r['balance'] for r in rows)
    lines = [f"- {r['owner']}: {money(r['balance'])} ({_label(r['type'])}, reported by {r['holder'] or 'unknown'}, property ID {r['property_id']})" for r in rows]
    return len(rows), tot, '\n'.join(lines)

def autoreply(form):
    email = form.get('email', [''])[0].strip().lower(); company = form.get('company', [''])[0].strip()
    source = form.get('source', [''])[0]; tier = form.get('tier', [''])[0]
    n, tot, report = (match_report(company) if (company and source in ('scan', 'alerts')) else (0, 0.0, ''))
    # owner alert: durable lead record (Render disk is ephemeral)
    send_mail(SUPPORT, f'[LEAD] {source} {company[:50]} {email}',
              f'source={source}\ncompany={company}\nemail={email}\ntier={tier}\nmatches={n} total={tot:.0f}\n\n{report}')
    if _replied.get(email, 0) > time.time() - 86400:
        return
    _replied[email] = time.time()
    if source == 'scan':
        pct = TIER_PCT.get(tier, 0.10); pc = int(round(pct * 100))
        link = f"{BASE}/start?c={quote(company[:80])}&e={quote(email)}&t={quote(tier or 'managed')}"
        rows = match_rows(company)
        tot = sum(r['balance'] for r in rows); n = len(rows)
        if n:
            top = rows[:5]
            lines = '\n'.join(f"  - {money(r['balance'])}  listed to {r['owner'].title()[:40]}: {_label(r['type'])}, reported by {(r['holder'] or 'unknown').title()[:40]}" for r in top)
            more = f"\n  - ...and {n-5} more account(s)" if n > 5 else ''
            subj = f"{company[:45]}: California is holding {money(tot)} that looks like yours"
            txt = f"""Hi,

You asked us to check {company}. The California State Controller is holding {money(tot)} across {n} account(s) that appear to belong to you:

{lines}{more}

There is no deadline on these accounts. But business claims are not like the personal ones. The State wants proof that your company (or a predecessor under a former name, merger or DBA) owns each account, an officer's signature, and it can take up to 180 days to decide. That paperwork is where claims tend to stall, and it is the part we take off your plate:

  1. We confirm which matches are really yours (name changes, mergers, old addresses).
  2. We tell you exactly which documents the Controller needs and prepare the claim packet.
  3. You sign. We follow the claim until the State pays.

What it costs: $0 up front, and $0 if the State does not pay. If it does, our fee is {pc}% of what you recover: {money(tot*pct)} on {money(tot)}, so you keep {money(tot*(1-pct))}. California caps this kind of fee at 10% (CCP section 1582), and the written agreement lists every property and amount before you sign anything.

Start in 60 seconds (no payment, no SSN, no bank login):
{link}

Or just reply START to this email.

If you would rather file it yourself, that is free at claimit.ca.gov. Either way, I would not leave {money(tot)} sitting there.

A name match is not proof of ownership; we verify each one before anything is filed.

Recover Cash, operated by {OPERATOR}  |  {ADDRESS}  |  {SUPPORT}
We are a private company, not the State of California. Reply STOP and we will not email you again.
"""
        else:
            subj = f"{company[:45]}: no exact match yet, but that is not the end of it"
            txt = f"""Hi,

You asked us to check {company}. We found no open California business accounts under that exact name in our snapshot.

That does not always mean there is nothing. Business money is often filed under a former name, a DBA, a company that was merged or acquired, or a misspelling, and the State's file changes daily.

We can run the full sweep: every former name, DBA and subsidiary you give us, checked against the live State records. It costs $0 up front, and $0 if we find nothing. If we find money and the State pays you, our fee is {pc}% of what you recover (California caps it at 10%, CCP section 1582).

Tell us your former names and DBAs here (60 seconds, no payment, no SSN):
{link}

Or reply to this email with them.

Recover Cash, operated by {OPERATOR}  |  {ADDRESS}  |  {SUPPORT}
We are a private company, not the State of California. Reply STOP and we will not email you again.
"""
    elif source.startswith('state:') or source == 'alerts':
        subj = 'Your request to Recover Cash'
        txt = f"""Hi,

Thanks for your request ({source}). Searching and claiming unclaimed property is free through each state's official program, and we can point you to the right one. Reply to this email with your business name and the state(s) you operate in and we will send the specific steps and proof-of-ownership documents that state requires.

Reply "stop" and we will not email you again.

Recover Cash, operated by {OPERATOR}  |  {ADDRESS}
{SUPPORT}
"""
    else:
        return
    send_mail(email, subj, txt)

def start_page(company, email, tier, ref=''):
    pct = TIER_PCT.get(tier, 0.10); pc = int(round(pct * 100))
    tot = sum(r['balance'] for r in match_rows(company)) if company else 0
    head = f"Claim the {money(tot)} for {esc(company)}" if tot else "Start your claim"
    if ref and company:
        body = f"""<div class=hero><div class=wrap><h1>{head}</h1><p class=sub>Two fields and you are done. We email you the written agreement listing every property. You sign only after you read it. You pay nothing unless the State pays you.</p></div></div>
<section><div class=wrap><div class=card><form method=post action="/start"><input type=hidden name=tier value="{esc(tier,True)}"><input type=hidden name=source value="start"><input type=hidden name=ref value="{esc(ref,True)}"><input type=hidden name=company value="{esc(company,True)}">
<div class=lf style="flex-direction:column;gap:12px"><input name=contact placeholder="Your name" autocomplete="name" required style="font-size:18px;padding:14px">
<input name=email type=email placeholder="Work email" autocomplete="email" required style="font-size:18px;padding:14px">
<label style="font-size:15px"><input type=checkbox name=auth value=1 required> I am an owner or officer of {esc(company)}, or authorized to act for it.</label>
<input name=website style="position:absolute;left:-9999px" tabindex=-1 autocomplete=off>
<button class=btn style="font-size:19px;padding:16px">Send me the agreement</button></div>
<p class=micro style="color:var(--muted)">Our fee is {pc}% of what the State actually pays you, and only then (California caps it at 10%, CCP section 1582). Prefer to file yourself? It is free at <a href="{OFFICIAL}">claimit.ca.gov</a>. We are a private company, not the State.</p></form></div></div></section>"""
        return layout(f'Claim for {company[:40]} | {BRAND}', 'Start your claim', body, '/start')
    body = f"""<div class=hero><div class=wrap><h1>{head}</h1><p class=sub>Tell us who signs for the company. No payment, no SSN, no bank login. Nothing is owed unless the State pays you.</p></div></div>
<section><div class=wrap><div class=card><form method=post action="/start"><input type=hidden name=tier value="{esc(tier,True)}"><input type=hidden name=source value="start"><input type=hidden name=ref value="{esc(ref,True)}">
<div class=lf style="flex-direction:column;gap:10px"><input name=company placeholder="Business name" value="{esc(company,True)}" required>
<input name=contact placeholder="Your name" required><input name=title placeholder="Your title (owner, CEO, CFO...)" required>
<input name=email type=email placeholder="Work email" value="{esc(email,True)}" required><input name=phone placeholder="Phone (optional)">
<textarea name=note rows=3 placeholder="Former names, DBAs, mergers or subsidiaries (optional, helps us find more)" style="padding:12px;border:1px solid var(--line,#ccd);border-radius:8px;font:inherit"></textarea>
<label style="font-size:14px"><input type=checkbox name=auth value=1 required> I am an owner or officer of this business, or authorized to act for it.</label>
<input name=website style="position:absolute;left:-9999px" tabindex=-1 autocomplete=off>
<button class=btn>Send me the agreement to review</button></div>
<p class=micro style="color:var(--muted)">What happens next: we email you a written agreement that lists every property, its amount and who holds it. You sign only after you have read it. Our fee is {pc}% of what the State actually pays you (California caps it at 10%, CCP section 1582). Prefer to file yourself? It is free at <a href="{OFFICIAL}">claimit.ca.gov</a>.</p></form></div></div></section>"""
    return layout(f'Start your claim | {BRAND}', 'Start your claim', body, '/start')

def start_thanks(email):
    body = f"""<div class=hero><div class=wrap><h1>Got it. <em>Check your inbox.</em></h1><p class=sub>We sent a confirmation to {esc(email)}. You will receive the written agreement and property disclosure there. Nothing is owed until the State pays you.</p></div></div>"""
    return layout(f'Request received | {BRAND}', 'Request received', body, '/start')

def start_flow(form):
    g = lambda k, n=200: form.get(k, [''])[0].strip()[:n]
    company, email, contact = g('company'), g('email'), g('contact')
    n, tot, report = match_report(company) if company else (0, 0.0, '')
    send_mail(SUPPORT, f'[START] {company[:50]} {money(tot) if n else ""} {email}',
              f"READY FOR AGREEMENT\ncompany={company}\ncontact={contact} ({g('title')})\nemail={email}\nphone={g('phone')}\ntier={g('tier')}\nnote={g('note', 400)}\nauthorized={g('auth')}\nmatches={n} total={tot:.0f}\n\n{report}", reply_to=email)
    pct = TIER_PCT.get(g('tier'), 0.10)
    agree_link = f"{BASE}/agree?k={make_token({'c': company, 'n': contact, 't': g('title'), 'e': email, 'tier': g('tier') or 'managed', 'ts': int(time.time())})}" if n else '(we are verifying your match and will send it shortly)'
    send_mail(email, f'Your agreement to review: {company[:50]}' if n else f'Received: your claim request for {company[:50]}',
f"""Hi {contact.split(' ')[0] if contact else ''},

We have your request for {company}. Next:

  1. Review your written agreement and disclosure here. It lists each property, its amount, who reported it and the State Controller's address where you can claim it directly: {agree_link}
  2. If you agree, type your name to sign. You sign only after reading it.
  3. We prepare the claim packet and tell you exactly which proof-of-ownership documents are needed.

Our fee is {int(round(pct*100))}% of what the State pays you, and only after it pays (California caps it at 10%, CCP section 1582). You never pay before that.

If you have former names, DBAs or old addresses, reply with them and we will include them in the search.

Recover Cash, operated by {OPERATOR}  |  {ADDRESS}  |  {SUPPORT}
We are a private company, not the State of California. Reply STOP and we will not email you again.
""", reply_to=SUPPORT)


# ---------- agreement + e-sign (CCP 1582) ----------
import hmac, hashlib, base64
SCO_ADDR = "State Controller's Office, Unclaimed Property Division, P.O. Box 942850, Sacramento, CA 94250-5873"

def _secret(): return (_env('RESEND_API_KEY') or 'dev-secret').encode()
def make_token(d):
    raw = base64.urlsafe_b64encode(json.dumps(d, separators=(',', ':')).encode()).decode().rstrip('=')
    return raw + '.' + hmac.new(_secret(), raw.encode(), hashlib.sha256).hexdigest()[:32]
def read_token(k):
    try:
        raw, sig = k.rsplit('.', 1)
        if not hmac.compare_digest(sig, hmac.new(_secret(), raw.encode(), hashlib.sha256).hexdigest()[:32]): return None
        d = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
        return d if time.time() - d.get('ts', 0) < 30 * 86400 else None
    except Exception:
        return None

def agreement_text(company, contact, title, tier):
    pct = TIER_PCT.get(tier, 0.10); pc = int(round(pct * 100))
    rows = match_rows(company)[:40]; tot = sum(r['balance'] for r in rows)
    sched = '\n'.join(f"  {i+1}. {r['owner']} | {money(r['balance'])} | {_label(r['type'])} | reported by {r['holder'] or 'unknown'} | property ID {r['property_id']}" for i, r in enumerate(rows)) or '  (no properties matched; this agreement cannot be signed)'
    return f"""PROPERTY RECOVERY SERVICES AGREEMENT AND DISCLOSURE
(California Code of Civil Procedure section 1582)

Provider: Recover Cash, operated by {OPERATOR}, {ADDRESS} ("Provider"), {SUPPORT}
Owner: {company}, represented by {contact}, {title} ("Owner")

PART 1. DISCLOSURE (read before signing)
a) Nature and value of the property. The California State Controller's Office lists the unclaimed property in Schedule A below, with a combined listed value of {money(tot)} (as shown in the Controller's public file; the amounts and the owner match are not verified until the Controller approves a claim).
b) The Controller is in possession of this property. It is held by the State of California, not by Provider.
c) You can claim this property directly from the Controller at no cost, online at {OFFICIAL} or by mail to: {SCO_ADDR}. Phone: (800) 992-4647. Provider is a private company, not the State of California or any state agency.

SCHEDULE A: properties listed to the Owner's name
{sched}

PART 2. AGREEMENT
1. Services. Provider will confirm which Schedule A properties belong to Owner, prepare Owner's claim forms and a list of required proof-of-ownership documents, {'submit and track the claim, and respond to State requests for information' if tier != 'assist' else 'and give Owner instructions to sign and file the packet'}. Owner decides what is filed and signs all claim forms. Provider does not give legal or tax advice.
2. Fee. Owner pays Provider {pc}% of the amount the Controller actually pays Owner on Schedule A properties ("Recovered Amount"). This is below the 10% maximum allowed by section 1582. No fee is owed on any amount the Controller does not pay.
3. When fee is due. No fee or other compensation of any kind is owed before the Controller approves the claim and pays the property to Owner. Provider will invoice Owner after payment; payment is due within 14 days of the invoice.
4. No upfront charges. Provider charges no retainer, setup, filing or expense fee. Owner reimburses nothing if the claim is denied.
5. Owner's statements. Owner states that the signer is an owner, officer or authorized representative of the Owner, that the Schedule A properties belong to the Owner (or its predecessor), and that Owner has not assigned them to anyone else. Owner will give Provider truthful information.
6. Cancellation. Owner may cancel by emailing {SUPPORT} at any time before the Controller pays; no fee is owed on a cancelled claim that Owner then files directly. Owner will tell Provider if the Controller pays a claim filed by anyone other than Provider for these properties.
7. No guarantee. The Controller decides each claim and may deny or reduce it. Processing for business claims can take up to 180 days.
8. Additional properties. Properties located later for Owner's former names or subsidiaries are covered only if Owner approves them in writing (email suffices) and receives the same disclosure for them.
9. Privacy. Provider uses Owner's information only to perform this agreement and will not sell it. Provider will not ask for an SSN or bank login.
10. Law. This agreement is governed by California law. Owner may at any time assert that the compensation is excessive or unjust (section 1582(a)(3)).
"""

def agree_page(tok):
    d = read_token(tok)
    if not d: return layout('Link expired', '', '<div class=wrap style="padding:60px 20px"><h2>This agreement link is invalid or expired.</h2><p>Email ' + SUPPORT + ' and we will send a new one.</p></div>')
    txt = agreement_text(d['c'], d['n'], d['t'], d['tier'])
    body = f"""<div class=hero><div class=wrap><h1>Review your agreement</h1><p class=sub>Read the disclosure first. Nothing is owed unless the State pays you. You can still claim it yourself for free at <a href="{OFFICIAL}">claimit.ca.gov</a>.</p></div></div>
<section><div class=wrap><div class=card><pre style="white-space:pre-wrap;font:inherit;font-size:14px;line-height:1.5">{esc(txt)}</pre>
<form method=post action="/sign"><input type=hidden name=k value="{esc(tok, True)}">
<div class=lf style="flex-direction:column;gap:10px"><input name=signer placeholder="Type your full legal name to sign" required>
<label style="font-size:14px"><input type=checkbox name=agree value=1 required> I have read the disclosure and agreement above, I am authorized to sign for {esc(d['c'])}, and I agree to be bound by it.</label>
<button class=btn>Sign agreement</button></div></form></div></div></section>"""
    return layout(f'Agreement | {BRAND}', 'Agreement', body, '/agree')

def sign_flow(form, ip, ua):
    d = read_token(form.get('k', [''])[0]); signer = form.get('signer', [''])[0].strip()[:120]
    if not d or not signer or form.get('agree', [''])[0] != '1': return None
    txt = agreement_text(d['c'], d['n'], d['t'], d['tier'])
    stamp = time.strftime('%F %T UTC', time.gmtime())
    rec = f"{txt}\nELECTRONIC SIGNATURE\nSigned by: {signer} on behalf of {d['c']}\nTitle on file: {d['t']}\nDate/time: {stamp}\nEmail: {d['e']}\nIP: {ip}\nUser-agent: {ua[:120]}\nSigned after viewing the disclosure at {BASE}/agree.\n"
    send_mail(SUPPORT, f"[SIGNED] {d['c'][:50]} {d['e']}", rec, reply_to=d['e'])
    send_mail(d['e'], f"Your signed agreement: {d['c'][:50]}", f"Thank you, {signer.split(' ')[0]}. Your signed copy is below. Next we prepare your claim packet and email you the exact documents needed. You owe nothing unless and until the State pays you.\n\n{rec}\n\nRecover Cash, operated by {OPERATOR}  |  {ADDRESS}  |  {SUPPORT}\n", reply_to=SUPPORT)
    return d

def signed_page(d):
    body = f"""<div class=hero><div class=wrap><h1>Signed. <em>Next: your claim packet.</em></h1><p class=sub>A signed copy is on its way to {esc(d['e'])}. We will email the exact proof-of-ownership documents the State needs for {esc(d['c'])}. Nothing is owed unless the State pays you.</p></div></div>"""
    return layout(f'Signed | {BRAND}', 'Signed', body, '/agree')


# ---------- all-in-one screen ----------
# PARTNERS: set a url ONLY after a written partner approval. While url is None we do not refer anyone; we show the free self-serve route.
PARTNERS = {}   # e.g. {'amazon': {'name': 'SellerVault', 'url': 'https://...'}}
CATS = [
 ('unclaimed', 'Unclaimed property', 'Old refunds, vendor checks, deposits and overpayments the State is holding for your business.', 'Any business that has existed for a few years', 'Search the State file yourself for free. In California we can also do the whole claim for you: instant scan, 10% cap, $0 unless the State pays.', OFFICIAL, 'Official search (free)', 'Months'),
 ('amazon', 'Amazon FBA reimbursements', 'Lost, damaged or mis-measured inventory and fee errors that Amazon owes sellers.', 'You sell on Amazon with FBA', 'Check Seller Central > Reports > Fulfillment > Reimbursements and file case claims within Amazon\'s window. Specialist audit firms charge a share of what they recover.', 'https://sellercentral.amazon.com', 'Seller Central (free, do it yourself)', 'Weeks'),
 ('parcel', 'Parcel shipping refunds', 'Late-delivery and billing-adjustment credits from UPS, FedEx and others.', 'You ship parcels on a business account', 'Carriers publish money-back guarantees and let you claim credits in your online account. Audit firms do it for a share.', 'https://www.ups.com/us/en/support/shipping-support/money-back-guarantee', 'UPS guarantee claims (free)', 'Weeks'),
 ('cards', 'Card chargebacks and processing fees', 'Disputes you could win back, and statement fees you may be overpaying.', 'You accept cards online or in person', 'Respond to disputes in your processor dashboard before the deadline. Compare your statement fees against your contract.', None, '', 'Weeks'),
 ('utility', 'Utility and telecom bill errors', 'Billing errors, wrong tax or rate classes, and tax-exempt status you are not using.', 'You pay commercial power, gas, water or phone bills', 'Ask the provider to audit the account rate and any tax exemption. Audit firms work on a share of savings.', None, '', 'Months'),
 ('tax', 'Tax credits and overpayments', 'Sales and use tax overpaid, fuel tax credits, R&amp;D credits.', 'You pay sales tax, run vehicles off-road, or build products or software', 'Ask your CPA. These are tax-professional work and we do not file them.', 'https://www.irs.gov/forms-pubs/about-form-6765', 'IRS Form 6765, R&amp;D credit (free)', 'Months'),
 ('settle', 'Class actions and settlements', 'Open settlements with business claim deadlines.', 'You bought from the named company in the period', 'We list open ones by deadline on the home page.', '/#more', 'See open settlements', 'Varies'),
]
CAT_BY = {c[0]: c for c in CATS}

def recover_page():
    track('recover_view')
    cards = ''
    for k, t, what, who, how, url, ulabel, when in CATS:
        mine = ' <span class="tag hot">We do this</span>' if k == 'unclaimed' else ''
        link = f'<p><a href="{esc(url,True)}" rel="nofollow noopener" target=_blank>{ulabel}</a></p>' if url else ''
        cards += (f'<label class=card style="display:block;cursor:pointer"><input type=checkbox name=cat value={k} style="float:right;width:22px;height:22px">'
                  f'<span class=tag>{when} to cash</span>{mine}<h3>{t}</h3><p>{what}</p><p><b>You:</b> {who}</p><p><b>Free route:</b> {how}</p>{link}</label>')
    body = f"""<div class=hero><div class=wrap><h1>One screen for <em>every dollar your business can recover</em></h1>
<p class=sub>Tick what applies. We tell you what is likely owed, the free way to claim each item yourself, and, for California unclaimed property, we can do the whole claim for you at $0 unless the State pays.</p></div></div>
<section><div class=wrap><form method=post action="/screen"><div class=money>{cards}</div>
<div class=offer style="margin-top:20px"><h2>Get your recovery checklist</h2><p class=lead>We email a checklist for what you ticked, plus a free California unclaimed-property scan for your company. No SSN, no bank login, no fee for the checklist.</p>
<div class=lf><input name=company placeholder="Business name" required><input name=email type=email placeholder="Work email" required><input type=hidden name=source value="screen"><input type=hidden name=tier value=""><button class=btn>Email me my checklist</button></div>
<p class=micro style="color:var(--muted)">Only California unclaimed property is a service we perform and charge for. For the other categories we point to free official routes. If we ever refer you to a partner we will say so and say if we are paid for it.</p></div></form></div></section>"""
    return layout(f'Business Money Recovery Screen: unclaimed property, refunds, credits | {BRAND}',
                  'Screen your business for recoverable money: unclaimed property, Amazon and parcel refunds, chargebacks, utility errors, tax credits and settlements. Free checklist.', body, '/recover')

def screen_reply(form):
    email = form.get('email', [''])[0].strip().lower(); company = form.get('company', [''])[0].strip()
    cats = [c for c in form.get('cat', []) if c in CAT_BY]
    send_mail(SUPPORT, f'[LEAD] screen {company[:50]} {email}', f'source=screen\ncompany={company}\nemail={email}\ncategories={",".join(cats) or "none ticked"}')
    if _replied.get(email, 0) > time.time() - 86400: return
    _replied[email] = time.time()
    n, tot, report = match_report(company) if company else (0, 0.0, '')
    parts = []
    for k in cats:
        _, t, what, who, how, url, ulabel, when = CAT_BY[k]
        plain = lambda x: re.sub(r'&amp;', '&', x)
        link = ''
        if url: link = f"\n  Link: {url if url.startswith('http') else BASE + url}"
        pr = PARTNERS.get(k)
        if pr and pr.get('url'): link += f"\n  Specialist (disclosure: we may be paid a referral fee if you sign up): {pr['name']} {pr['url']}"
        parts.append(f"* {plain(t)} (typical time to cash: {when})\n  {plain(what)}\n  Free route: {plain(how)}{link}")
    ca = (f"California unclaimed property: {n} possible match(es) worth {money(tot)} for {company}.\n{report}\nWe can claim these for you at $0 unless the State pays (10% cap, written agreement first): {BASE}/start?c={quote(company[:80])}&e={quote(email)}&t=managed" if n else
          "California unclaimed property: no exact-name match in our snapshot. Money is often filed under a former name or DBA; reply with those and we will check.")
    txt = f"Hi,\n\nHere is your recovery checklist for {company}.\n\n{ca}\n\n" + ('\n\n'.join(parts) if parts else 'You did not tick other categories; see ' + BASE + '/recover to add some.') + f"\n\nWe are a private company, not a state agency. Everything above can be done for free on your own. Reply to this email with questions; reply 'unsubscribe' to stop.\n\n{BRAND}\n{OPERATOR}\n{ADDRESS}\n"
    send_mail(email, f'{company[:40]}: your business money-recovery checklist', txt)


# ---------- programmatic SEO + guides ----------
SEO_MIN = 2500          # min total balance for a company page to exist
SEO_INDEX_TOP = 5000    # only the top N company pages go in the sitemap / are indexable
SNAP = 'December 2026'
_UP = {'Llc': 'LLC', 'Lp': 'LP', 'Llp': 'LLP', 'Usa': 'USA', 'Ca': 'CA', 'Us': 'US', 'Dba': 'DBA', 'Ii': 'II', 'Iii': 'III',
       'Pc': 'PC', 'Ltd': 'Ltd', 'Co': 'Co', 'Inc': 'Inc', 'Corp': 'Corp', 'Na': 'NA', 'Nv': 'NV', 'Ag': 'AG', 'Ibm': 'IBM', 'Hp': 'HP'}

def slugify(s):
    return re.sub(r'[^a-z0-9]+', '-', (s or '').lower()).strip('-')[:70]

def nice(s):
    out = []
    for w in (s or '').title().split():
        out.append(_UP.get(w.strip('.,'), w))
    return ' '.join(out)

BIZ_RE = r"\b(INC|INCORPORATED|LLC|L L C|CORP|CORPORATION|LP|LLP|LTD|LIMITED|CO|COMPANY|PLLC|GROUP|HOLDINGS|PARTNERS|ASSOCIATES|ENTERPRISES|INDUSTRIES|SYSTEMS|SERVICES|TECHNOLOGIES|SOLUTIONS|FOUNDATION|ASSOCIATION|BANK|INSURANCE|PARTNERSHIP|INTERNATIONAL|MANAGEMENT|PROPERTIES|CAPITAL)\b"
PERSONAL_RE = r"\b(TRUST|TRUSTEE|TTEE|TR|ESTATE|FAMILY|LIVING|REVOCABLE|IRREVOCABLE|FBO|UTMA|UGMA|IRA|DECEASED|MINOR|CUSTODIAN|CUST|HEIRS|ETAL|ET AL|JT TEN|TEN COM|SURVIVOR|BENEFICIARY|BENEFICIARIES)\b"
CO, CITY, CITY_TOP, TYPE_STATS = {}, {}, {}, []
def _build_seo():
    cur = DB.cursor()
    for n, cnt, tot, city in cur.execute(
            "select upper(OWNER_NAME), count(*), sum(bal), mode(upper(OWNER_CITY)) from p "
            "where is_bizish and pend=0 and paid=0 and bal>0 and OWNER_STATE='CA' and OWNER_NAME is not null "
            "and regexp_matches(upper(OWNER_NAME), ?) and not regexp_matches(upper(OWNER_NAME), ?) "
            "group by 1 having sum(bal)>=?", [BIZ_RE, PERSONAL_RE, SEO_MIN]).fetchall():
        sl = slugify(n)
        if len(sl) < 3: continue
        d = CO.setdefault(sl, {'names': [], 'n': 0, 'total': 0.0, 'city': city or ''})
        d['names'].append(n); d['n'] += cnt; d['total'] += tot
    ranked = sorted(CO, key=lambda k: -CO[k]['total'])
    for i, k in enumerate(ranked): CO[k]['rank'] = i; CO[k]['index'] = i < SEO_INDEX_TOP
    for c, cnt, tot in cur.execute(
            "select upper(OWNER_CITY), count(*), sum(bal) from p where is_bizish and pend=0 and paid=0 and bal>0 "
            "and OWNER_STATE='CA' and OWNER_CITY is not null group by 1 having count(*)>=100").fetchall():
        sl = slugify(c)
        if sl: CITY[sl] = {'name': nice(c), 'raw': c, 'n': int(cnt), 'total': float(tot)}
    for k in ranked:
        c = slugify(CO[k]['city'])
        if c in CITY and CO[k]['index']: CITY_TOP.setdefault(c, []).append(k)
    for t, cnt, tot in cur.execute(
            "select PROPERTY_TYPE, count(*), sum(bal) from p where is_bizish and pend=0 and paid=0 and bal>0 group by 1 order by 3 desc limit 12").fetchall():
        TYPE_STATS.append((_label(t), int(cnt), float(tot)))
    return ranked
RANKED = _build_seo()

def _crumb(items):
    return '<script type="application/ld+json">' + json.dumps({"@context": "https://schema.org", "@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i + 1, "name": n, "item": BASE + u} for i, (n, u) in enumerate(items)]}) + '</script>'

def _faq(qas):
    return '<script type="application/ld+json">' + json.dumps({"@context": "https://schema.org", "@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in qas]}) + '</script>'

def _co_link(k):
    return f'<a href="/company/{k}">{esc(nice(CO[k]["names"][0]))}</a>'

NOT_STATE = 'Recover Cash is a private company, not the State of California. You can search and claim for free at <a href="' + OFFICIAL + '" rel="nofollow noopener" target=_blank>claimit.ca.gov</a>.'

def company_page(slug):
    d = CO.get(slug)
    if not d: return None
    name = nice(d['names'][0]); total = d['total']
    ph = ','.join('?' * len(d['names']))
    rows = DB.cursor().execute(
        f"select PROPERTY_ID, PROPERTY_TYPE, bal, HOLDER_NAME from p where upper(OWNER_NAME) in ({ph}) and is_bizish and pend=0 and paid=0 and bal>0 and OWNER_STATE='CA' order by bal desc limit 60",
        d['names']).fetchall()
    tr = ''.join(f'<tr><td>{esc(str(r[0]))}</td><td>{esc(_label(r[1]))}</td><td>{esc(nice(r[3]) if r[3] else "Not listed")}</td><td><b>{money(r[2])}</b></td></tr>' for r in rows[:25])
    more = f'<p class=micro>Showing the 25 largest of {d["n"]} accounts.</p>' if d['n'] > 25 else ''
    city = nice(d['city']) if d['city'] else ''
    cslug = slugify(d['city'])
    near = [k for k in CITY_TOP.get(cslug, []) if k != slug][:8]
    nearhtml = ('<h3>Other businesses in ' + esc(city) + ' with unclaimed property</h3><ul>' + ''.join(f'<li>{_co_link(k)} &mdash; {money(CO[k]["total"])}</li>' for k in near) + '</ul>') if near else ''
    cityline = f' Listed address city: <a href="/city/{cslug}">{esc(city)}</a>.' if cslug in CITY else (f' Listed address city: {esc(city)}.' if city else '')
    link = f"/start?c={quote(name[:80])}&t=managed"
    title = f'{name[:48]}: {money(total)} Unclaimed Property (California)'
    desc = f'California\'s State Controller lists {d["n"]} unclaimed property account(s) worth {money(total)} under the name {name}. See what it is and how a business claims it.'
    qas = [(f'How much unclaimed property does {name} have in California?', f'The California State Controller\'s public file (snapshot {SNAP}) lists {d["n"]} open account(s) worth {money(total)} under the name {name}. A name match is not proof of ownership.'),
           (f'How does {name} claim this money?', f'The business (or an authorized representative) files a claim with the State Controller at claimit.ca.gov for free. Business claims need ownership and authority documents, and larger claims need a notarized affirmation. A paid finder may help, but California caps finder fees at 10%.')]
    body = f"""<div class=hero><div class=wrap><span class=tag>California State Controller data, snapshot {SNAP}</span>
<h1 style="margin-top:12px">{esc(name)}: <em>{money(total)}</em> in unclaimed property</h1>
<p class=sub>{d['n']} open account{'s' if d['n'] != 1 else ''} are listed under this name.{cityline} A name match is not proof of ownership, and some accounts may belong to a different company with a similar name.</p>
<a class=btn href="{esc(link, True)}">Is this your company? Start a claim ($0 unless the State pays)</a></div></div>
<section><div class=wrap><div class=card><h2>Accounts listed for {esc(name)}</h2>
<table class=k><tr><th align=left>Property ID</th><th align=left>Type</th><th align=left>Reported by</th><th align=left>Amount</th></tr>{tr}</table>{more}</div>
<div class=card style="margin-top:16px"><h2>How {esc(name)} can claim it</h2>
<ol><li><b>Confirm it is yours.</b> Check each account against your records, including former names, DBAs, mergers and old addresses.</li>
<li><b>Gather documents.</b> The Controller asks business claimants for proof of identity and authority, and proof the business operated at the reported address. Claims of $1,000 or more need a notarized affirmation.</li>
<li><b>File with the State.</b> Free at <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a>. Business claims can take about 180 days.</li></ol>
<p>Want help? We prepare the claim for a fee of up to 10% of what the State pays you (the legal cap under CCP &sect;1582), and nothing if it does not pay. {NOT_STATE} Read <a href="/guides/is-an-unclaimed-property-finder-legit">how to tell a legitimate finder from a scam</a>.</p></div>
<div class=card style="margin-top:16px">{nearhtml or '<p>Browse <a href="/cities">California cities</a> or <a href="/companies">the largest business balances</a>.</p>'}
<p class=micro>This page repeats public State Controller records. If you would rather your company not appear here, email {SUPPORT} and we will remove it.</p></div></div></section>"""
    robots = '' if d['index'] else '<meta name=robots content="noindex,follow">'
    return layout(title, desc, body, f'/company/{slug}', jsonld=robots + _crumb([('Home', '/'), ('Companies', '/companies'), (name, f'/company/{slug}')]) + _faq(qas))

def city_page(slug):
    c = CITY.get(slug)
    if not c: return None
    tops = CITY_TOP.get(slug, [])[:40]
    tr = ''.join(f'<tr><td>{_co_link(k)}</td><td><b>{money(CO[k]["total"])}</b></td><td>{CO[k]["n"]}</td></tr>' for k in tops)
    ts = DB.cursor().execute("select PROPERTY_TYPE, count(*), sum(bal) from p where is_bizish and pend=0 and paid=0 and bal>0 and OWNER_STATE='CA' and upper(OWNER_CITY)=? group by 1 order by 3 desc limit 6", [c['raw']]).fetchall()
    tl = ''.join(f'<li>{esc(_label(t))}: {money(s)} across {n} accounts</li>' for t, n, s in ts)
    name = c['name']
    title = f'Unclaimed Property for Businesses in {name}, CA: {big(c["total"])} Held'
    desc = f'California holds {big(c["total"])} in {c["n"]:,} unclaimed property accounts for businesses with a {name} address. See the largest balances and how to claim.'
    qas = [(f'How much unclaimed business property is listed in {name}, California?', f'About {big(c["total"])} across {c["n"]:,} open accounts for business owners with a {name} address (State Controller file, snapshot {SNAP}).')]
    body = f"""<div class=hero><div class=wrap><span class=tag>California State Controller data, snapshot {SNAP}</span>
<h1 style="margin-top:12px">Unclaimed property for businesses in <em>{esc(name)}, CA</em></h1>
<p class=sub>{c['n']:,} open accounts worth {big(c['total'])} are listed for business owners with a {esc(name)} address. Check your company in 10 seconds.</p>
<form class=scan action="/#results" style="margin-top:14px"><input name=name placeholder="Your business legal name" required><button class=btn>Scan free</button></form></div></div>
<section><div class=wrap><div class=card><h2>Where the money sits in {esc(name)}</h2><ul>{tl}</ul></div>
<div class=card style="margin-top:16px"><h2>Largest balances</h2><table class=k><tr><th align=left>Business</th><th align=left>Total</th><th align=left>Accounts</th></tr>{tr}</table>
<p class=micro>Public State Controller records. A name match is not proof of ownership. Email {SUPPORT} to have a listing removed.</p></div>
<div class=card style="margin-top:16px"><p>{NOT_STATE} See the <a href="/guides/how-to-claim-california-unclaimed-property-for-a-business">business claim guide</a>, or <a href="/recover">screen your business for other recoverable money</a>.</p></div></div></section>"""
    return layout(title, desc, body, f'/city/{slug}', jsonld=_crumb([('Home', '/'), ('Cities', '/cities'), (name, f'/city/{slug}')]) + _faq(qas))

def cities_index():
    items = sorted(CITY.items(), key=lambda kv: -kv[1]['total'])
    li = ''.join(f'<li><a href="/city/{k}">{esc(v["name"])}</a> &mdash; {big(v["total"])} ({v["n"]:,} accounts)</li>' for k, v in items)
    body = f'<div class=wrap style="padding:40px 20px"><h1>California cities: unclaimed business property</h1><p>Totals from the State Controller file (snapshot {SNAP}) for cities with at least 100 open business accounts.</p><ul>{li}</ul></div>'
    return layout('Unclaimed Business Property by California City | ' + BRAND, 'Unclaimed property held for businesses in each California city, with the largest balances.', body, '/cities', jsonld=_crumb([('Home', '/'), ('Cities', '/cities')]))

def companies_index():
    top = RANKED[:300]
    li = ''.join(f'<li>{_co_link(k)} &mdash; {money(CO[k]["total"])}</li>' for k in top)
    body = f'<div class=wrap style="padding:40px 20px"><h1>Largest unclaimed property balances held for California businesses</h1><p>The 300 largest business balances in the State Controller file (snapshot {SNAP}). Find yours with the <a href="/">free scanner</a>, or browse by <a href="/cities">city</a>.</p><ol>{li}</ol></div>'
    return layout('Largest Unclaimed Business Property Balances in California | ' + BRAND, 'The largest unclaimed property balances held by California for businesses, from public State Controller records.', body, '/companies', jsonld=_crumb([('Home', '/'), ('Companies', '/companies')]))

# ---- guides ----
def _types_table():
    return '<table class=k><tr><th align=left>Type</th><th align=left>Open accounts</th><th align=left>Total held</th></tr>' + ''.join(
        f'<tr><td>{esc(t)}</td><td>{n:,}</td><td>{big(s)}</td></tr>' for t, n, s in TYPE_STATS[:10]) + '</table>'

G = {}
def _g(slug, title, desc, qas, body):
    G[slug] = (title, desc, qas, body)

_g('how-to-claim-california-unclaimed-property-for-a-business',
   'How to Claim California Unclaimed Property for a Business (Step by Step)',
   'Find and claim unclaimed property owed to your company in California: where to search, what documents the State wants, how long it takes and what it costs.',
   [('Is it free to claim unclaimed property for a business in California?', 'Yes. The State Controller does not charge to search or file a claim at claimit.ca.gov. A paid finder may help, but California caps finder fees at 10% of the amount recovered.'),
    ('How long does a business claim take?', 'Business claims can take around 180 days because the State verifies ownership and authority documents.'),
    ('Is there a deadline to claim?', 'California does not set a deadline for owners to claim property the State Controller is holding.')],
   lambda: f"""<p>California's State Controller holds about {big(STAT_TOT)} in {STAT_N:,} unclaimed accounts belonging to businesses (snapshot {SNAP}). Most of it came from companies that never knew a vendor refund, overpayment or old deposit had been sent to the State. Here is the process, start to finish.</p>
<h2>1. Search every name your business has used</h2><p>Search <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a> by business name. Then repeat for former names, DBAs, names of companies you acquired or merged with, and common misspellings. You can also use our <a href="/">free scanner</a>, which searches the same public file and shows results in seconds.</p>
<h2>2. Match each account to your records</h2><p>Each listing shows who reported it (the holder), the type and the amount. A holder is usually a bank, insurer, utility or customer. Match it against your books before you claim. A similar name does not prove the money is yours.</p>
<h2>3. Gather the documents</h2><p>For a business, the Controller asks for proof of identity and authority to claim for the company, and proof the business operated at the reported address. Claims of $1,000 or more need a notarized affirmation. Requirements change, so check the current list at the claim site before you assemble the packet.</p>
<h2>4. File, then wait</h2><p>File online or by mail. Business claims can take about 180 days. The State may ask for more documents, so answer quickly.</p>
<h2>What does a paid finder cost?</h2><p>Nothing is required. If you hire one, California law (CCP &sect;1582) caps the fee at 10% of the recovery, requires a written agreement that discloses the property and how to claim directly, and does not allow a fee before the State pays. See <a href="/guides/is-an-unclaimed-property-finder-legit">how to spot a legitimate finder</a>.</p>
<h2>Where business money usually is</h2>{_types_table()}
<p>Want to see your own company? <a href="/">Run the free scan</a> or <a href="/cities">browse businesses by city</a>.</p>""")

_g('claim-unclaimed-property-for-a-dissolved-company',
   'Claiming Unclaimed Property for a Dissolved or Closed Company (California)',
   'A company that closed, merged or dissolved can still be owed money. Who can claim it in California, what proof the State asks for and where to start.',
   [('Can a dissolved company still claim unclaimed property in California?', 'Yes. Property stays with the State until claimed, so a dissolved company can still be owed money. The claimant must show they are legally entitled to claim for it, for example as a successor or authorized representative.'),
    ('What documents help prove the right to claim for a closed business?', 'Typically proof of the dissolution or merger, documents showing your authority or succession, and ID. Requirements vary, so confirm them with the State Controller before you file.')],
   lambda: f"""<p>Closing a company does not close its accounts at the State. Vendor checks that were never cashed, final refunds, utility deposits and insurance premium refunds can be reported to the State after a business shuts down, often to its old address.</p>
<h2>Who can claim</h2><p>The claimant must show they are entitled to the money. For a dissolved company that usually means a former officer or authorized person, a successor company after a merger or acquisition, or someone acting through a legal process. The exact standard depends on how the company ended, so confirm with the State Controller first.</p>
<h2>What to prepare</h2><ul><li>Proof of the dissolution, merger or name change (filings from the Secretary of State).</li><li>Proof of your role or authority.</li><li>Proof the company operated at the reported address.</li><li>Photo ID and, for claims of $1,000 or more, a notarized affirmation.</li></ul>
<h2>Search under every name</h2><p>Check the old legal name, DBAs and acquired companies at <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a>, or with our <a href="/">free scanner</a>. Our <a href="/guides/unclaimed-property-after-a-business-name-change-merger-or-move">name change and merger guide</a> shows what to search.</p>
<p>If the paperwork is the hard part, a finder can handle it. Fees are capped at 10% in California. Read the <a href="/guides/is-an-unclaimed-property-finder-legit">legitimacy checklist</a> first.</p>""")

_g('california-unclaimed-property-finder-fee-cap',
   'California Unclaimed Property Finder Fees: The 10% Cap Explained (CCP 1582)',
   'What California law allows unclaimed property finders to charge, what the written agreement must say and when a fee can be collected.',
   [('What is the maximum finder fee in California?', 'California Code of Civil Procedure section 1582 caps a finder\'s fee at 10% of the amount recovered.'),
    ('Can a finder charge me before the State pays?', 'No. Under CCP 1582 as we read it, no fee may be collected before the State approves the claim and pays.')],
   lambda: f"""<p>If someone offers to recover your business's unclaimed property for a share, California law sets the ground rules (Code of Civil Procedure &sect;1582). This is a plain-language summary, not legal advice. Read the statute or ask counsel before signing anything.</p>
<h2>The rules</h2><ul><li><b>10% cap.</b> The fee cannot exceed 10% of the amount recovered.</li><li><b>Written agreement.</b> It must be in writing and signed by you after the finder has disclosed the nature and value of the property, that the Controller holds it, and how you can claim it directly.</li><li><b>Timing.</b> An agreement made before the property was reported and delivered to the Controller is not valid. No fee is due before the State approves and pays the claim.</li></ul>
<h2>What this means for you</h2><p>You never have to pay to search or to claim; both are free at <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a>. A finder sells time and paperwork. Compare their fee to the amount, and ask what they will actually do.</p>
<p>Our fee on California business claims is up to 10% of what the State pays you, and $0 if it does not pay. See the <a href="/#how">process</a> or <a href="/">scan your business</a>.</p>""")

_g('is-an-unclaimed-property-finder-legit',
   'Is an Unclaimed Property Finder Legit? A Checklist Before You Sign',
   'Unsolicited emails and letters about unclaimed money are sometimes legitimate and sometimes scams. Seven checks to run before you share anything.',
   [('How can I tell if an unclaimed property finder is legitimate?', 'Check that the money appears on the official state site, that the fee is within the legal cap, that nothing is due up front, that there is a written agreement, and that they never ask for your SSN or bank login by email.')],
   lambda: f"""<p>You may receive a letter or email saying your business has unclaimed money. Some are genuine, and some are scams. Run these checks.</p>
<ol><li><b>Verify the money exists.</b> Search your name at <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a> (free). If it is not there, be careful.</li>
<li><b>No up-front fee.</b> A finder should only collect after the State pays you.</li>
<li><b>Fee within the cap.</b> California caps it at 10% (CCP &sect;1582).</li>
<li><b>Written agreement.</b> Read it before signing. It should describe the property and tell you that you can claim directly.</li>
<li><b>No SSN or bank login by email.</b> Never send these to an unverified sender.</li>
<li><b>They say who they are.</b> A legitimate finder is not pretending to be the State. We are a private company, and we say so on every page.</li>
<li><b>No pressure.</b> Business claims take months. If someone says you must act today, walk away.</li></ol>
<p>Everything we do can be done by you for free. If you want our help, <a href="/">scan your business</a> first and decide afterward.</p>""")

_g('unclaimed-property-after-a-business-name-change-merger-or-move',
   'Business Name Change, Merger or Move? Where to Look for Unclaimed Property',
   'Money is often filed under an old name, a DBA or a former address. A checklist of names and variants to search.',
   [('Why does unclaimed property show up under an old company name?', 'Holders report property under the name and address on their records. If you changed your name, merged or moved, payments and refunds may still be filed under the old details.')],
   lambda: f"""<p>Holders report unclaimed property under the name and address they had on file, not your current ones. So the money often sits under details you stopped using years ago.</p>
<h2>Names to search</h2><ul><li>Every legal name, including before any name change.</li><li>DBAs and trade names.</li><li>Companies you acquired or merged with.</li><li>With and without Inc, LLC, Corp, and with "and" vs "&amp;".</li><li>Common misspellings and abbreviations.</li><li>Owner or officer names for sole proprietors.</li></ul>
<h2>Where the money comes from</h2>{_types_table()}
<h2>Search the State file</h2><p>Use <a href="{OFFICIAL}" rel="nofollow noopener" target=_blank>claimit.ca.gov</a> or our <a href="/">free scanner</a>. Our full-sweep service searches every former name and DBA you give us.</p>""")

_g('what-business-unclaimed-property-is-made-of',
   'What Is Business Unclaimed Property? The Types California Holds',
   'Checking accounts, vendor checks, accounts payable, premium refunds and more: what business unclaimed property is and how much of each type California holds.',
   [('What kinds of unclaimed property do businesses have?', 'Common types are checking account balances, accounts payable and vendor checks, insurance premium refunds, credit balances on receivables, cashier\'s checks and securities.')],
   lambda: f"""<p>Business unclaimed property is money or assets a company owns that another organization could not deliver and had to turn over to the State. California's file currently lists {STAT_N:,} open business accounts worth {big(STAT_TOT)} (snapshot {SNAP}).</p>
<h2>Biggest categories</h2>{_types_table()}
<h2>Examples</h2><ul><li><b>Vendor checks:</b> a payment sent to an old address and never cashed.</li><li><b>Credit balances:</b> a supplier owes you a refund after an overpayment.</li><li><b>Premium refunds:</b> an insurer returns part of a premium.</li><li><b>Checking accounts:</b> a closed or forgotten account.</li></ul>
<p>Check yours with the <a href="/">free scan</a>, or <a href="/recover">screen for other money your business may be owed</a>.</p>""")


# ---- all-in-one category guides (informational; free routes first; we perform only CA unclaimed property) ----
_REC = '<div class=card style="margin:20px 0"><b>Not sure what applies to your business?</b> Tick what fits on the <a href="/recover">free one-page screen</a> and we email a checklist with the free official route for each item. No SSN, no bank login.</div>'
_DISC = '<p class=micro>General information, not legal, tax or financial advice. Programs, windows and deadlines change; confirm current terms with the provider. We only perform California unclaimed-property claims; for everything else this page points to free routes you can use yourself.</p>'

_g('business-money-recovery-checklist',
   'Business Money Recovery Checklist: 8 Places Your Company May Be Owed Money',
   'A practical checklist for owners and bookkeepers: unclaimed property, Amazon FBA reimbursements, carrier refunds, chargebacks, processing fees, utility errors, tax credits and settlements.',
   [('Where can a small business find money it is owed?', 'Common sources are state unclaimed property, marketplace reimbursements (such as Amazon FBA), carrier late-delivery and billing credits, winnable card chargebacks, overpaid processing fees, utility billing errors, tax credits and class-action settlements.')],
   lambda: f"""<p>Most businesses leave money on the table because each source lives in a different system and nobody owns the checking. Work this list once a quarter. Every item has a free do-it-yourself route.</p>
<ol><li><b><a href="/guides/how-to-claim-california-unclaimed-property-for-a-business">State unclaimed property.</a></b> Old vendor checks, deposits and refunds held by the State. Free search at your state's official site (<a href="/states">all states</a>).</li>
<li><b><a href="/guides/amazon-fba-reimbursement-claims-guide">Amazon FBA reimbursements.</a></b> Lost or damaged inventory and fee errors.</li>
<li><b><a href="/guides/shopify-payments-reserve-or-payout-hold-what-to-do">Held payouts and reserves.</a></b> Why a processor holds funds and how to get them reviewed.</li>
<li><b><a href="/guides/john-deere-repair-services-settlement-claim-deadline-dec-31-2026">Deere repair settlement.</a></b> $99M class action; claim deadline December 31, 2026.</li>
<li><b><a href="/guides/amazon-fba-2027-fee-changes-what-sellers-should-check">Amazon 2027 FBA fee changes.</a></b> What changes January 15 and February 1.</li>
<li><b><a href="/guides/ups-fedex-late-delivery-refunds-for-businesses">Parcel carrier refunds.</a></b> Late deliveries and billing adjustments.</li>
<li><b><a href="/guides/how-to-fight-a-card-chargeback-as-a-merchant">Card chargebacks.</a></b> Disputes you can contest with evidence before the deadline.</li>
<li><b><a href="/guides/audit-your-merchant-processing-fees">Processing fees.</a></b> Statement fees that do not match your contract.</li>
<li><b>Utility and telecom billing.</b> Wrong rate class, wrong taxes, or a tax exemption you qualify for and do not use. Ask the provider to audit the account.</li>
<li><b><a href="/guides/small-business-rd-tax-credit-basics">Tax credits and overpayments.</a></b> R&amp;D credit, sales and use tax overpayments. A CPA's job.</li>
<li><b>Class-action settlements.</b> Open settlements with business claim deadlines. See the open list on the <a href="/">home page</a>.</li></ol>{_REC}{_DISC}""")

_g('amazon-fba-reimbursement-claims-guide',
   'Amazon FBA Reimbursements: How Sellers Find and Claim Money Amazon Owes',
   'Lost inventory, damaged units, inbound shipment shortages and fee errors can all be reimbursable. How to check yourself in Seller Central, and what audit firms do.',
   [('Does Amazon automatically reimburse FBA sellers for lost inventory?', 'Amazon reimburses many lost and damaged units automatically, but not all of them. Sellers can compare their own records with the Reimbursements report and open a case for the gaps.'),
    ('Do I need a paid service to get FBA reimbursements?', 'No. Seller Central has the reports and the case tools. Audit services automate the comparison and usually charge a share of what they recover.')],
   lambda: f"""<p>Amazon's fulfillment network handles a lot of units, and some get lost, damaged or measured wrongly. Amazon reimburses many of these on its own, but not all. The gap is where sellers can recover money. Amazon's rules and claim windows change. Seller-tool publishers report that most lost-or-damaged claim windows were cut from 18 months to about 60 days in October 2024; see our <a href="/guides/amazon-fba-reimbursement-deadlines-60-day-rule">2026 deadlines guide</a> and confirm in Seller Central Help.</p>
<h2>What is commonly reimbursable</h2><ul><li>Inventory lost or damaged in a fulfillment center.</li><li>Inbound shipments where received units are fewer than what you sent.</li><li>Customer returns that were never returned to inventory or were refunded without the item coming back.</li><li>Fee errors, such as a wrong item size or weight tier that made fees too high.</li></ul>
<h2>How to check it yourself (free)</h2><ol><li>In Seller Central, open the reimbursement and inventory adjustment reports under Reports &gt; Fulfillment.</li><li>Compare what you shipped against what was received and what was reimbursed.</li><li>For gaps, open a support case with your shipment ID, SKU counts and proof such as invoices.</li><li>Keep invoices and shipment records. Amazon may ask for proof of cost.</li></ol>
<h2>What paid services do</h2><p>Reimbursement audit companies connect to your account, run these comparisons automatically and file cases. They typically take a percentage of what is recovered. That can make sense at volume. If you have a few SKUs, doing it by hand once a quarter often works.</p>{_REC}{_DISC}""")

_g('ups-fedex-late-delivery-refunds-for-businesses',
   'UPS and FedEx Late Delivery Refunds for Businesses: What You Can Claim',
   'Carrier money-back guarantees, billing adjustments and incorrect surcharges can all produce credits on a business shipping account. How to check and claim.',
   [('Can a business get a refund for a late UPS or FedEx delivery?', 'Often, depending on the service level and your contract. Carriers publish service guarantees for certain services and have suspended or changed them at times, so check current terms in your account or contract.')],
   lambda: f"""<p>If your business ships a lot, small carrier errors add up: deliveries that miss a guaranteed date, wrong weight or dimension adjustments, address-correction fees and surcharges that should not apply. Credits are usually claimed in the carrier's online account.</p>
<h2>Where credits come from</h2><ul><li><b>Service guarantees.</b> Per carrier terms as summarized by parcel publishers in October 2026, the money-back guarantees are active only for express services (UPS Next Day Air and 2nd Day Air A.M.; FedEx overnight services and 2Day A.M.), not for Ground. A refund covers the transportation charge of the late shipment, not surcharges. The claim window is reported as 15 calendar days, counted from the invoice date at FedEx and from the scheduled delivery date at UPS. Negotiated contracts may waive the guarantee. Verify against your carrier terms.</li><li><b>Billing adjustments.</b> Weight and dimension re-measurements, residential or delivery-area surcharges, and duplicate charges.</li><li><b>Contract terms.</b> Negotiated accounts may have their own claim rules.</li></ul>
<h2>Do it yourself</h2><ol><li>Export 3 to 6 months of invoices from your carrier account.</li><li>Filter for shipments that arrived after the promised date, and for adjustments and surcharges.</li><li>File the guarantee or billing-dispute claim in your account within the carrier's stated window.</li><li>Keep tracking and proof-of-delivery records.</li></ol>
<h2>Audit firms</h2><p>Parcel audit services do this at scale, usually for a share of recoveries. They fit businesses with significant monthly parcel spend.</p>{_REC}{_DISC}""")

_g('how-to-fight-a-card-chargeback-as-a-merchant',
   'How to Fight a Card Chargeback as a Merchant: A Practical Checklist',
   'Respond before the deadline, with the right evidence. What to gather, how to submit in your processor dashboard and when not to fight.',
   [('How do I win a chargeback dispute as a merchant?', 'Respond inside the deadline set by your processor, and submit evidence that matches the reason code: proof of delivery, customer communication, signed terms, and receipts.'),
    ('Is it always worth fighting a chargeback?', 'No. If the customer is right or the fee to contest exceeds the amount, accepting the loss can be cheaper.')],
   lambda: f"""<p>A chargeback pulls the money back from your account and often adds a fee. You can contest many of them. Deadlines vary by processor and card network, and they are short, so respond in your dashboard as soon as the notice arrives.</p>
<h2>Steps</h2><ol><li><b>Read the reason code.</b> Fraud, product not received, not as described and duplicate charge each need different evidence.</li><li><b>Collect evidence that matches it.</b> Proof of delivery or service, order confirmation, customer emails, IP and device logs for online orders, your refund and cancellation policy and proof the customer accepted it.</li><li><b>Submit before the deadline</b> in your processor's dispute tool. Keep it short and factual.</li><li><b>Track outcomes</b> by reason code to spot a fixable pattern, such as an unclear billing descriptor.</li></ol>
<h2>When not to fight</h2><p>If the customer is right, or the contest fee plus your time exceeds the amount, accept it and fix the cause. High dispute rates can put your account at risk, so prevention matters as much as winning.</p>
<h2>Services</h2><p>Chargeback management services automate evidence and submission, usually for a share of recovered disputes. We do not offer this. Use your processor's tools for free first.</p>{_REC}{_DISC}""")

_g('audit-your-merchant-processing-fees',
   'How to Audit Your Merchant Processing Fees (Find Overcharges Yourself)',
   'Statement fees are easy to misread. How to check your effective rate, spot add-on fees and compare them against your contract.',
   [('How do I know if I am overpaying card processing fees?', 'Divide total fees by total card volume to get your effective rate, then compare it with your contract and with quotes from other processors. Look for add-on fees you did not agree to.')],
   lambda: f"""<p>Processing statements bundle interchange, network assessments and processor markup, plus monthly and compliance fees. Small differences compound at volume.</p>
<ol><li><b>Compute your effective rate.</b> Total fees &divide; total card volume for the month. Track it over several months.</li><li><b>Read the pricing model.</b> Flat-rate, tiered and interchange-plus statements look different. Interchange-plus shows the markup separately.</li><li><b>Hunt for add-ons.</b> PCI fees, statement fees, minimums, batch fees and gateway fees you did not expect.</li><li><b>Compare against your contract</b> line by line. Disputed fees can be raised with your processor.</li><li><b>Get competing quotes</b> with the same statement. Switching can have early termination fees, so read your agreement.</li></ol>
<p>This is a do-it-yourself check. We do not sell processing or take a cut of savings.</p>{_REC}{_DISC}""")

_g('small-business-rd-tax-credit-basics',
   'Small Business R&D Tax Credit: Basics and When to Ask a CPA',
   'What the federal research credit covers, who may qualify, and why this one belongs with a tax professional.',
   [('Can a small business claim the R&D tax credit?', 'Possibly. The federal credit applies to qualified research expenses such as wages, supplies and contract research for developing or improving products, processes or software. Eligibility is technical, so ask a CPA.')],
   lambda: f"""<p>The federal research credit rewards businesses that develop or improve products, processes or software through qualifying experimentation. It is claimed on IRS Form 6765. Some young companies can apply part of it against payroll taxes, subject to limits that change, so confirm current rules.</p>
<h2>Commonly involved costs</h2><ul><li>Wages of employees doing the research.</li><li>Supplies used in the process.</li><li>A share of contract research costs.</li></ul>
<h2>Why a CPA</h2><p>Eligibility depends on documentation and on a four-part test of the work. Poor records are the usual failure point. Rules on how research costs are treated for tax have changed recently, so get current advice. We do not prepare or file tax credits.</p>
<p>Free IRS resource: <a href="https://www.irs.gov/forms-pubs/about-form-6765" rel="nofollow noopener" target=_blank>About Form 6765</a>.</p>{_REC}{_DISC}""")

_g('unclaimed-property-check-for-accountants-and-bookkeepers',
   'Unclaimed Property Check for Accountants and Bookkeepers: Add It to Your Close',
   'A 10-minute client service: search each client in the state unclaimed property file and flag balances. A simple process and where we can help.',
   [('Why should accountants check clients for unclaimed property?', 'Clients often have old vendor checks, deposits and refunds held by the state under former names or addresses. Finding them is a low-effort value-add during year-end or onboarding.')],
   lambda: f"""<p>Unclaimed property is easy to miss because nobody gets a notice you read. A quick search per client is a useful value-add at onboarding, year-end or after a name change or merger.</p>
<h2>A 10-minute process</h2><ol><li>List each client's legal names, DBAs and prior names.</li><li>Search each at the state's official site. Free. Start with <a href="/states">your states</a>.</li><li>Check for accounts that match your records, and for related entities.</li><li>Tell the client what you found and the free way to claim it.</li></ol>
<p>For California we search the State Controller file instantly and show matches with amounts. Use our <a href="/">free scanner</a>. If your client wants help with paperwork, we prepare claims for up to 10% of what the State pays and $0 if it does not pay (written agreement; CCP &sect;1582 cap). We are not offering you or your clients anything beyond that, and we do not pay for referrals.</p>
<p>Questions or a bulk list of clients to check? Email {SUPPORT}.</p>{_REC}{_DISC}""")

_g('amazon-fba-reimbursement-deadlines-60-day-rule',
   'Amazon FBA Reimbursement Deadlines in 2026: The 60-Day Rule and What to Check Monthly',
   'Since October 2024 most FBA lost-or-damaged claims must be filed within 60 days, not 18 months. The windows, how Amazon values units now, and a monthly routine.',
   [('How long do I have to claim lost or damaged FBA inventory?', 'Under the policy reported by seller-tool publishers since October 23, 2024, claims for units lost or damaged in a fulfillment center must be filed within about 60 days of when the loss or damage was recorded, not 18 months. Confirm the current window in Seller Central Help.'),
    ('When can I claim a customer return that never came back?', 'Reported US window: no earlier than 60 days and no later than 120 days after the refund. Amazon often reimburses these on its own, so the claim is for cases it missed.'),
    ('How much does Amazon pay per unit?', 'Reported since March 31, 2025: the unit manufacturing (sourcing) cost, not the selling price. If no cost is on file Amazon uses its own estimate, so keeping unit costs current in Seller Central matters.')],
   lambda: f"""<p>Older guides still say sellers have 18 months to claim lost inventory. According to current seller-tool publishers, that changed on October 23, 2024. The short window means a loss you notice in a quarterly review may already be too late to claim.</p>
<h2>The windows (US marketplace, as widely reported)</h2><ul><li><b>Lost or damaged in a fulfillment center:</b> file within roughly 60 days of the date the loss or damage is recorded (look at the date on the Inventory Ledger row, not the day you noticed).</li><li><b>Refunded customer return that never came back:</b> the claim opens about 60 days after the refund and closes about 120 days after it. Filing earlier fails, and so does filing later.</li><li><b>Inbound shortages, removal orders and fee errors:</b> have their own windows in Amazon's FBA inventory reimbursement policy. Read the current policy page in Seller Central Help.</li></ul>
<p>Amazon changes these rules. Treat the numbers above as a checklist of what to verify, and confirm each one in Seller Central before relying on it.</p>
<h2>What Amazon pays</h2><p>Publishers report that since March 31, 2025, reimbursement for inventory not tied to a customer order is based on your manufacturing (sourcing) cost, not the selling price. If you never entered a cost, Amazon uses its own estimate, which can be lower than your invoice. Enter and update unit costs so that estimate is not used.</p>
<h2>A monthly 20-minute routine (free)</h2><ol><li>Export the Inventory Ledger and the Reimbursements report for the last 60 days.</li><li>List units marked lost or damaged that have no matching reimbursement.</li><li>List refunded orders where the item was not returned, and note the 60-to-120-day window dates.</li><li>Open a case per gap with the shipment ID, SKU counts and your supplier invoice.</li><li>Put the claim deadlines on a calendar. The window is the part sellers most often miss.</li></ol>
<h2>When a paid tool helps</h2><p>Reimbursement audit tools run the same comparison automatically, and many charge a percentage of recoveries. They can make sense at volume; at a few SKUs a monthly manual check is often enough. We do not perform FBA claims. This page is a free checklist; see the <a href="/guides/amazon-fba-reimbursement-claims-guide">general FBA guide</a> too.</p>{_REC}{_DISC}""")

_g('shopify-payments-reserve-or-payout-hold-what-to-do',
   'Shopify Payments Reserve or Payout Hold: What It Means and How to Get Funds Released',
   'Why Shopify Payments holds part of your payouts, fixed vs percentage reserves, where to see the terms, and a step-by-step way to get the reserve reviewed.',
   [('Why is Shopify holding part of my payouts?', 'Shopify says reserves protect against losses from disputes and refunds. A reserve can follow signals such as elevated chargebacks, a rising refund rate, long delivery timelines, annual subscriptions, or sudden volume surges.'),
    ('How do I see how long the reserve lasts?', 'In Shopify admin go to Finance > Payouts and open Reserve. The message shows the reason, the percentage if it is percentage-based and the date funds are held until. The full terms are in the email Shopify sent you.'),
    ('Can I appeal a reserve?', 'It depends on how it was placed. Shopify says a reserve placed after a manual review may invite a reply to appeal, while an automatic reserve (for example from a high-chargeback program) is removed when its listed requirements are met.')],
   lambda: f"""<p>If your payouts suddenly shrink, a reserve is a common reason. Shopify's own help page explains the rules; here is the practical version, with the source linked at the end.</p>
<h2>Two kinds of reserve</h2><ul><li><b>Fixed amount:</b> a set sum held for a set time, e.g. $1,000 for 120 days.</li><li><b>Percentage-based:</b> a share of each sale held for a period, e.g. 10% of each transaction for 120 days; the other 90% is paid out normally.</li></ul>
<p>Each reserve has an expiry date. At that date a risk review decides whether to lift, maintain, reduce or increase it. If it is lifted, the held amount goes into upcoming payouts, which can take several business days.</p>
<h2>What to do, in order</h2><ol><li><b>Read the reserve email</b> Shopify sent. It lists the reason, the amount or percentage, the end date and any requirements to remove it.</li><li><b>Open Finance &gt; Payouts &gt; Reserve</b> and export the reserve transactions to CSV so you have the numbers.</li><li><b>Find the driver.</b> Compare your chargeback rate, refund rate and any sales spike against the reasons in the email. Fix the cause: clearer delivery dates, faster shipping updates, better product descriptions, and fighting disputes with evidence (see our <a href="/guides/how-to-fight-a-card-chargeback-as-a-merchant">chargeback checklist</a>).</li><li><b>If the email invites a reply, reply once, in writing, with facts:</b> what changed, the dates, proof of fulfillment and tracking, and what you changed to reduce risk. Keep it short and polite.</li><li><b>If the email lists requirements, meet them.</b> Shopify says those reserves are removed automatically once the requirements are met and cannot be appealed by reply.</li><li><b>Plan cash flow</b> around the end date rather than waiting on support replies.</li></ol>
<h2>Do not</h2><ul><li>Open a second processor account to hide the problem. That can break your processor's terms.</li><li>Pay anyone who promises to "unfreeze" funds for an upfront fee. Use the processor's own channels.</li></ul>
<p>Source: <a href="https://help.shopify.com/en/manual/payments/shopify-payments/payouts/reserves" rel="nofollow noopener" target=_blank>Shopify Help Center, Reserves in Shopify Payments</a>. Other processors (Stripe, PayPal, TikTok Shop) have their own reserve rules; check their current terms. We do not recover held processor funds; this is a free checklist.</p>{_REC}{_DISC}""")

_g('employee-retention-credit-2026-status-scams-and-what-to-do',
   'Employee Retention Credit in 2026: Is It Still Open, and What to Do About Letters and Scams',
   'The ERC covers wages paid before 2022, so new claims are generally closed. What the IRS says about pending claims, disallowance letters, withdrawals and ERC mills.',
   [('Can I still claim the Employee Retention Credit in 2026?', 'The ERC applies to qualified wages paid after March 12, 2020 and before January 1, 2022, and the only way to claim it is on a federal employment tax return. Filing windows for those periods have generally passed, so a new claim is unlikely to be available. Confirm with a CPA and the IRS ERC page.'),
    ('My ERC claim was disallowed. What now?', 'The IRS says that if you received Letter 105-C and disagree, you may request an administrative appeal, have the Independent Office of Appeals review it, or file suit. See the IRS page on Letter 105-C.'),
    ('How do I withdraw an incorrect ERC claim?', 'The IRS offers a withdrawal program for claims that have not been paid, or paid by check that you have not cashed or deposited. Using it can avoid audits, repayment, penalties and interest.')],
   lambda: f"""<p>The Employee Retention Credit is a frequent topic because promoters used it heavily, and the IRS has warned about improper claims. If you are asking "can I still get ERC money", the honest answer for most businesses is that the filing windows have generally closed. This page covers the cases that are still live.</p>
<h2>What the IRS page says</h2><ul><li>The credit applied to qualified wages paid after March 12, 2020 and before January 1, 2022.</li><li>The only way to claim it is on a federal employment tax return. Anyone who incorrectly claims the credit has to pay it back and may owe penalties and interest.</li><li>As of the week ending 11/20/2026 the IRS reported about 10,800 claims still in various stages (under review, pending payment or disallowance, under audit, awaiting review of disallowance responses, or with Appeals). The page is updated monthly.</li></ul>
<h2>If you filed a claim and are waiting</h2><p>Check the IRS ERC page for current processing status and keep your records: payroll reports, your eligibility analysis (government orders or gross-receipts decline) and the preparer's workpapers.</p>
<h2>If your claim was disallowed (Letter 105-C)</h2><p>The IRS lists three options: an administrative appeal, review by the Independent Office of Appeals, or a lawsuit. Deadlines on the letter matter. A CPA or tax attorney who did not sell you the claim is the right person to read it.</p>
<h2>If you think your claim was wrong</h2><p>The IRS has a withdrawal program for claims not yet paid, or paid by a check you have not cashed. It exists to avoid audits, repayments, penalties and interest. Talk to a reputable tax professional first.</p>
<h2>Red flags from the IRS</h2><ul><li>Unsolicited ads, calls, emails or texts from someone you do not know.</li><li>Claims that eligibility can be determined within minutes.</li><li>Pressure to "apply" for money you may not qualify for.</li></ul>
<p>We do not prepare ERC claims. Source: <a href="https://www.irs.gov/coronavirus/employee-retention-credit" rel="nofollow noopener" target=_blank>IRS, Employee Retention Credit</a>. For money a business may actually still be owed, see the <a href="/guides/business-money-recovery-checklist">business money recovery checklist</a>.</p>{_REC}{_DISC}""")

_g('john-deere-repair-services-settlement-claim-deadline-dec-31-2026',
   'John Deere Repair Services Settlement: Who Can Claim and the December 31, 2026 Deadline',
   'A $99 million class settlement covers farms and businesses that bought repair services for Deere large agricultural equipment from 2018 to May 2026. Who qualifies, the dates, and how to file free.',
   [('Who is in the John Deere repair services settlement?', 'Per the official settlement website, the class is all persons and entities that purchased Repair Services for Deere Large Agricultural Equipment from John Deere or its authorized Dealers in the United States between January 10, 2018 and May 18, 2026.'),
    ('What is the deadline to claim money?', 'Claims must be submitted on or before December 31, 2026. A claim form is the only way to receive money. The exclusion and objection deadline was December 4, 2026, and the final approval hearing is January 19, 2027.'),
    ('How much is the settlement and when is it paid?', 'The settlement is $99 million in cash plus interest accruing since January 15, 2026, plus injunctive relief. Payments are not made unless the court approves the settlement and it becomes final.')],
   lambda: f"""<p>This is the most time-sensitive business class action we found this month: farms, custom operators and repair shops that paid Deere or its dealers for service on large agricultural equipment may be owed money, and the claim deadline is days away.</p>
<h2>The facts, from the official settlement site</h2><ul><li><b>Case:</b> In re Deere &amp; Company Repair Services Antitrust Litigation, Case No. 3:22-cv-50188 (MDL No. 3030), U.S. District Court, Northern District of Illinois.</li><li><b>Allegation:</b> Deere withheld repair tools for large agricultural equipment so customers had to use authorized dealers and paid more. Deere denies wrongdoing and the court has not decided who is right.</li><li><b>Money:</b> $99 million in cash plus interest since January 15, 2026, plus injunctive relief requiring Deere to make repair tools available.</li><li><b>Who is covered:</b> anyone who purchased Repair Services for Deere Large Agricultural Equipment from Deere or its authorized dealers in the US between January 10, 2018 and May 18, 2026.</li><li><b>Claim deadline:</b> December 31, 2026. Filing a claim form is the only way to receive money.</li><li><b>Final approval hearing:</b> January 19, 2027. No money is paid until the court approves the settlement and it becomes final.</li></ul>
<h2>What to gather before you file</h2><ol><li>Dealer invoices or service records for repairs on large ag equipment since January 2018. Check email, your accounting software and your dealer portal.</li><li>The equipment make, model and serial numbers.</li><li>Your business name and tax details exactly as on the invoices.</li><li>If you changed entities or sold equipment, note who actually paid the invoices.</li></ol>
<h2>How to file</h2><p>Use the official settlement website, <a href="https://deererepairsettlement.com/" rel="nofollow noopener" target=_blank>deererepairsettlement.com</a>, and read the notice and the FAQs there for the claim form requirements. Filing is free. Nobody needs to be paid to file this claim for you, and be wary of anyone who offers to do it for a cut without telling you the free route exists.</p>
<p>We do not file this claim and we have no connection to the settlement administrator. This page is general information, not legal advice. Deadlines can change, so confirm them on the official site.</p>
<p>Other money a business may be owed, from parcel late-delivery refunds to payment reserves, is in the <a href="/guides/business-money-recovery-checklist">business money recovery checklist</a>.</p>{_REC}{_DISC}""")

_g('amazon-fba-2027-fee-changes-what-sellers-should-check',
   'Amazon FBA 2027 Fee Changes: What Changes January 15 and February 1, and What to Check',
   'Amazon announced 2027 US referral and FBA fee updates: average fulfillment fee up about $0.19 per unit from January 15, and new storage rules from February 1. What changes and a seller checklist.',
   [('When do the 2027 Amazon FBA fee changes start?', 'Per the Amazon announcement of November 5, 2026, most changes take effect January 15, 2027. The storage changes (removing the storage utilization surcharge, merging aged inventory into one age-based storage rate, and a new low-inventory-level fee test) take effect February 1, 2027.'),
    ('How much will FBA fulfillment fees rise?', 'Amazon says fulfillment fees will rise by $0.19 per unit sold on average, about 0.8% of the average item selling price. The effect varies by product, size and price, and some fees will fall.'),
    ('Is the fuel and logistics surcharge going away?', 'No. Amazon says the FBA fuel and logistics surcharge, introduced in April 2026, remains unchanged and will keep being reviewed.')],
   lambda: f"""<p>Amazon published its 2027 US referral and FBA fee update on November 5, 2026. Everything below is from Amazon's own announcement; read the full fee schedule in Seller Central before you reprice.</p>
<h2>What Amazon says is changing</h2><ul><li><b>Fulfillment fees (from January 15, 2027):</b> up about $0.19 per unit sold on average, around 0.8% of the average item price. Some products go up, others down.</li><li><b>Fuel and logistics surcharge:</b> unchanged.</li><li><b>Storage utilization surcharge:</b> eliminated effective February 1, 2027.</li><li><b>Aged inventory surcharge:</b> removed and combined with monthly storage fees into a single age-based rate. Amazon says inventory that turns in under six months sees flat or lower fees, and aged inventory costs more.</li><li><b>Low-inventory-level fee:</b> from February 1 it applies only when inventory falls below 28 days of supply, judged on actual shipments in the four weeks before and after the assessment date.</li></ul>
<h2>A seller checklist before January 15</h2><ol><li>Open Amazon's Fee Change Comparison dashboard and the Revenue Calculator to see the effect per SKU.</li><li>Find SKUs where margin disappears and decide whether to reprice, bundle or stop.</li><li>Look at old, slow inventory. Under the new age-based rate it gets more expensive, so removal or liquidation may beat storage.</li><li>Check that product dimensions and weights on your listings match reality. Fees are set by size tier, and a wrong measurement means you are charged too much.</li><li>Keep unit costs current in Seller Central. Reimbursements for lost or damaged units are reported to use your cost, see the <a href="/guides/amazon-fba-reimbursement-deadlines-60-day-rule">60-day reimbursement guide</a>.</li></ol>
<h2>Why this matters for money you may be owed</h2><p>A fee increase makes every past overcharge and every missed reimbursement worth more per unit. If you have never compared your Inventory Ledger with your reimbursements, do it now; the claim windows are short.</p>
<p>Source: <a href="https://sellingpartners.aboutamazon.com/update-to-us-referral-and-fulfillment-by-amazon-fees-for-2027" rel="nofollow noopener" target=_blank>Amazon Selling Partners, Update to US Referral and Fulfillment by Amazon fees for 2027</a>. We do not provide FBA claims; this page is a free checklist.</p>{_REC}{_DISC}""")

def guides_index():
    li = ''.join(f'<li><a href="/guides/{k}">{esc(v[0])}</a><br><small>{esc(v[1])}</small></li>' for k, v in G.items())
    body = f'<div class=wrap style="padding:40px 20px"><h1>Business unclaimed property guides</h1><ul style="line-height:1.7">{li}</ul></div>'
    return layout('Business Unclaimed Property Guides (California) | ' + BRAND, 'Plain-language guides to finding and claiming unclaimed property for businesses in California.', body, '/guides', jsonld=_crumb([('Home', '/'), ('Guides', '/guides')]))

def guide_page(slug):
    g = G.get(slug)
    if not g: return None
    title, desc, qas, bodyf = g
    inner = bodyf()
    cta = '<div class=card style="margin:24px 0"><b>Check your business now.</b> Free 10-second scan of California\'s State Controller file. <form class=scan action="/#results" style="margin-top:14px"><input name=name placeholder="Your business legal name" required><button class=btn>Scan free</button></form></div>'
    body = f'<div class=wrap style="padding:40px 20px;max-width:800px"><h1>{esc(title)}</h1>{inner}{cta}<p class=micro>{NOT_STATE} Information current as of {SNAP}; rules change. This is not legal or tax advice.</p></div>'
    ld = '<script type="application/ld+json">' + json.dumps({"@context": "https://schema.org", "@type": "Article", "headline": title, "description": desc, "dateModified": "2026-12-13", "author": {"@type": "Organization", "name": BRAND}, "publisher": {"@type": "Organization", "name": BRAND}}) + '</script>'
    return layout(title + ' | ' + BRAND, desc, body, f'/guides/{slug}', jsonld=ld + _crumb([('Home', '/'), ('Guides', '/guides'), (title, f'/guides/{slug}')]) + _faq(qas))

def seo_route(p):
    """returns (html, code) or None"""
    pg = None
    if p.startswith('/company/'): pg = company_page(p[9:])
    elif p.startswith('/city/'): pg = city_page(p[6:])
    elif p == '/cities': pg = cities_index()
    elif p == '/companies': pg = companies_index()
    elif p == '/guides': pg = guides_index()
    elif p.startswith('/guides/'): pg = guide_page(p[8:])
    else: return None
    if pg is None: return layout('Not found', '', '<div class=wrap style="padding:60px 20px"><h2>Page not found</h2><a href="/">Back to the scanner</a></div>'), 404
    return pg, 200

def seo_urls():
    return ['/guides', '/cities', '/companies'] + [f'/guides/{k}' for k in G] + [f'/city/{k}' for k in CITY] + [f'/company/{k}' for k in RANKED[:SEO_INDEX_TOP]]

# ---------- server ----------
class H(BaseHTTPRequestHandler):
    def send(self, data, ct='text/html; charset=utf-8', code=200):
        if isinstance(data, str): data = data.encode()
        self.send_response(code); self.send_header('Content-Type', ct); self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store' if 'html' in ct and self.command == 'POST' else 'public, max-age=300')
        self.end_headers(); self.wfile.write(data)

    def do_POST(self):
        n = int(self.headers.get('Content-Length', 0)); form = parse_qs(self.rfile.read(min(n, 8000)).decode())
        path = urlparse(self.path).path
        email = form.get('email', [''])[0].strip()
        if path in ('/lead', '/lead/more'):
            if not EMAIL.match(email):
                return self.send(layout('Check your email', '', '<div class=wrap style="padding:60px 20px"><h2>That email does not look right.</h2><p><a href="javascript:history.back()">Go back</a></p></div>'), code=400)
            if form.get('website', [''])[0]:
                return self.send(thanks(email, 'x'))
            if path == '/lead/more':
                form['source'] = ['details']; form['company'] = ['']
            save_lead(form)
            if path == '/lead':
                threading.Thread(target=autoreply, args=(form,), daemon=True).start()
            else:
                threading.Thread(target=lambda: send_mail(SUPPORT, '[LEAD+] details ' + email, 'phone=%s\nnote=%s\nemail=%s' % (form.get('phone',[''])[0][:60], form.get('note',[''])[0][:300], email)), daemon=True).start()
            return self.send(thanks(email, form.get('source', [''])[0]))
        if path == '/screen':
            if not EMAIL.match(email):
                return self.send(layout('Check your email', '', '<div class=wrap style="padding:60px 20px"><h2>That email does not look right.</h2><p><a href="javascript:history.back()">Go back</a></p></div>'), code=400)
            if form.get('website', [''])[0]:
                return self.send(thanks(email, 'x'))
            form['source'] = ['screen:' + ','.join(c for c in form.get('cat', []) if c in CAT_BY)]
            save_lead(form)
            threading.Thread(target=screen_reply, args=(form,), daemon=True).start()
            return self.send(thanks(email, 'screen'))
        if path == '/sign':
            d = sign_flow(form, self.headers.get('X-Forwarded-For', self.client_address[0]).split(',')[0].strip(), self.headers.get('User-Agent', ''))
            return self.send(signed_page(d) if d else layout('Cannot sign', '', '<div class=wrap style="padding:60px 20px"><h2>We could not record that signature.</h2><p>Please go back, type your name and tick the box, or email ' + SUPPORT + '.</p></div>'), code=200 if d else 400)
        if path == '/start':
            if not EMAIL.match(email):
                return self.send(layout('Check your email', '', '<div class=wrap style="padding:60px 20px"><h2>That email does not look right.</h2><p><a href="javascript:history.back()">Go back</a></p></div>'), code=400)
            if form.get('website', [''])[0]:
                return self.send(start_thanks(email))
            _ref = re.sub(r'[^A-Za-z0-9]', '', form.get('ref', [''])[0])[:12]
            form['source'] = ['letter:' + _ref if _ref else 'start']
            save_lead(form)
            threading.Thread(target=start_flow, args=(form,), daemon=True).start()
            return self.send(start_thanks(email))
        self.send('not found', 'text/plain', 404)

    def do_GET(self):
        u = urlparse(self.path); q = {k: v[0] for k, v in parse_qs(u.query).items()}; p = u.path.rstrip('/') or '/'
        host = self.headers.get('Host', 'localhost'); proto = self.headers.get('X-Forwarded-Proto', 'http')
        if q.get('utm_source'): track('visit', '|'.join([q.get('utm_source','')[:30], q.get('utm_campaign','')[:60], p[:80]]))
        if p in ('/', '/business', '/scan'):
            self.send(home(q.get('name', '').strip()[:120], q.get('city', '').strip()[:60]))
        elif p == '/recover':
            self.send(recover_page())
        elif (_sr := seo_route(p)) is not None:
            self.send(_sr[0], code=_sr[1])
        elif p == '/start':
            self.send(start_page(q.get('c', '')[:120], q.get('e', '')[:120], q.get('t', 'managed')[:12]))
        elif p.startswith('/l/'):
            code = re.sub(r'[^A-Za-z0-9]', '', p[3:])[:12]
            comp = ''
            if len(code) == 8:
                try:
                    r = DB.cursor().execute("select OWNER_NAME from p where is_bizish and upper(left(md5(OWNER_NAME),8))=? limit 1", [code.upper()]).fetchone()
                    comp = r[0] if r else ''
                except Exception: comp = ''
            track('letter_visit', code + '|' + comp[:60])
            self.send(start_page(comp, '', 'managed', ref=code.upper()))
        elif p == '/agree':
            self.send(agree_page(q.get('k', '')))
        elif p in ('/privacy', '/terms'):
            self.send(legal_page(p[1:]))
        elif p == '/states':
            self.send(states_index())
        elif p.startswith('/state/') and p[7:] in BY_SLUG:
            self.send(state_page(BY_SLUG[p[7:]]))
        elif p == '/api/search':
            self.send(json.dumps(search(q.get('name', ''), q.get('city', ''), q.get('zip', ''))), 'application/json')
        elif p == '/cdf4631d54adecc967881cf3c7a35200.txt':
            self.send('cdf4631d54adecc967881cf3c7a35200', 'text/plain')
        elif p == '/og.png':
            self.send(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'og.png'), 'rb').read(), 'image/png')
        elif p == '/google34949fdfb72d79d4.html':
            self.send('google-site-verification: google34949fdfb72d79d4.html', 'text/html')
        elif p == '/robots.txt':
            self.send(f'User-agent: *\nAllow: /\nDisallow: /l/\nDisallow: /agree\nDisallow: /api/\nSitemap: {proto}://{host}/sitemap.xml\n', 'text/plain')
        elif p == '/sitemap.xml':
            urls = ['/', '/recover', '/states', '/privacy', '/terms'] + [f"/state/{s['slug']}" for s in STATES] + seo_urls()
            self.send('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' +
                      ''.join(f'<url><loc>{proto}://{host}{x}</loc></url>' for x in urls) + '</urlset>', 'application/xml')
        elif p == '/healthz':
            self.send('ok', 'text/plain')
        else:
            self.send(layout('Not found', '', '<div class=wrap style="padding:60px 20px"><h2>Page not found</h2><a href="/">Back to the scanner</a></div>'), code=404)

    def log_message(self, *a): pass

if __name__ == '__main__':
    print('http://127.0.0.1:8808')
    ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '8808'))), H).serve_forever()
