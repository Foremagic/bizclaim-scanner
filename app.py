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

def layout(title, desc, body, path='/', jsonld=''):
    return f"""<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta name="google-site-verification" content="8MZnTkLcOZrNdPeiiJmsBdI98dj32RYn-lLGYWZEy70"><title>{esc(title)}</title><meta name=description content="{esc(desc,True)}">
<meta property=og:title content="{esc(title,True)}"><meta property=og:description content="{esc(desc,True)}"><meta property=og:type content=website>
<link rel=canonical href="https://claim.recovercash.org{esc(path,True)}"><meta property=og:url content="https://claim.recovercash.org{esc(path,True)}"><meta name=twitter:card content=summary>{jsonld}<style>{CSS}</style>
<nav><div class=wrap><a class=brand href="/">{BRAND}<b>.</b></a><div><a href="/recover">All-in-one screen</a><a href="/#how">How it works</a><a href="/states">All states</a><a href="/#faq">FAQ</a></div></div></nav>
{body.replace('<input type=hidden name=source','<input name=website value="" style="position:absolute;left:-9999px" tabindex=-1 autocomplete=off aria-hidden=true><input type=hidden name=source')}
<footer><div class=wrap><p><b>{BRAND} is operated by {OPERATOR} It is a private company, not the State of California or any state agency.</b> Contact: {SUPPORT}. <a href="/privacy">Privacy</a> &middot; <a href="/terms">Terms</a>. Mailing address: {ADDRESS}. Searching and claiming unclaimed property through the official state program is free. Match data comes from the California State Controller's public file (snapshot, may be out of date); a name match is not proof of ownership. We never ask for your SSN or bank login on this site. California fee rules: CCP &sect;1582 (10% cap, no fee before the State pays, written agreement signed by the claimant). State rules and program listings were compiled from public sources in December 2026 and change; confirm with the official source before acting. This is not legal or tax advice.</p></div></footer>
</html>"""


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
        if p in ('/', '/business', '/scan'):
            self.send(home(q.get('name', '').strip()[:120], q.get('city', '').strip()[:60]))
        elif p == '/recover':
            self.send(recover_page())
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
        elif p == '/google34949fdfb72d79d4.html':
            self.send('google-site-verification: google34949fdfb72d79d4.html', 'text/html')
        elif p == '/robots.txt':
            self.send(f'User-agent: *\nAllow: /\nDisallow: /l/\nDisallow: /agree\nDisallow: /api/\nSitemap: {proto}://{host}/sitemap.xml\n', 'text/plain')
        elif p == '/sitemap.xml':
            urls = ['/', '/recover', '/states', '/privacy', '/terms'] + [f"/state/{s['slug']}" for s in STATES]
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
