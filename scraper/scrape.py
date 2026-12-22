#!/usr/bin/env python3
"""
Scarica le offerte settimanali di Lidl, Conad e Coop (zona Nonantola) e Carrefour Casalecchio
e scrive data/offerte.json per l'app "Spesa di Famiglia".

Gira da solo su GitHub Actions ogni settimana. Se una catena fallisce,
le sue offerte precedenti restano e l'app mostra un avviso.
"""
import hashlib, io, json, re, shutil, sys, time, traceback, unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = DATA / "offerte.json"
IMG_DIR = DATA / "img"
VOL_DIR = DATA / "vol"          # pagine dei volantini, da sfogliare dentro l'app
VOL_LARGH = 900                  # larghezza pagine salvate (leggibili su iPhone, file leggeri)
VOL_QUAL = 66                    # qualità JPEG delle pagine
VOL_VER = f"{VOL_LARGH}-{VOL_QUAL}"  # se cambia, le pagine già salvate vengono ricompresse
CFG = json.loads((ROOT / "scraper" / "negozi.json").read_text(encoding="utf-8"))

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
MIN_OFFERTE = 3  # sotto questa soglia una catena è considerata "non aggiornata"


# ---------------------------------------------------------------- utilità
def log(*a):
    print(*a, flush=True)


def prezzo(v):
    """'1,39 €' / 1.39 / '~1,50 €~' -> 1.39 (float) oppure None."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return round(float(v), 2) if 0 < v < 5000 else None
    m = re.search(r"(\d{1,4})[.,](\d{2})", str(v))
    return round(float(f"{m.group(1)}.{m.group(2)}"), 2) if m else None


SIGLE = {"dop", "igp", "doc", "docg", "igt", "uht", "bio", "xl", "xxl"}
PICCOLE = {"di", "e", "con", "al", "alla", "allo", "alle", "ai", "del", "della",
           "dei", "delle", "in", "per", "da", "a", "o", "la", "il", "lo", "le", "gli"}


def bel_nome(s):
    """'LO SPAGHETTO N.104 VOIELLO' -> 'Lo Spaghetto N.104 Voiello'."""
    s = re.sub(r"\s+", " ", (s or "")).strip(" -–")
    if not s:
        return s
    lettere = [c for c in s if c.isalpha()]
    if lettere and sum(c.isupper() for c in lettere) / len(lettere) > 0.7:
        parole = s.lower().split(" ")
        s = " ".join(p if (i and p in PICCOLE) else
                     (p.upper() if p in SIGLE else p[:1].upper() + p[1:])
                     for i, p in enumerate(parole))
    return s


def uid(*parti):
    return hashlib.sha1("|".join(str(p) for p in parti).encode()).hexdigest()[:12]


def iso(d):
    if not d:
        return None
    if isinstance(d, (int, float)):
        return datetime.fromtimestamp(d / 1000, tz=ZoneInfo("Europe/Rome")).date().isoformat()
    m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(d))
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(d))
    return m.group(1) if m else None


def rifiuta_cookie(page):
    for testo in ["Rifiuta tutto", "Rifiuta tutti", "Rifiuta", "Continua senza accettare",
                  "Solo necessari", "Accetta solo i necessari"]:
        try:
            b = page.get_by_role("button", name=re.compile(testo, re.I)).first
            if b.is_visible(timeout=800):
                b.click(timeout=1500)
                page.wait_for_timeout(500)
                return
        except Exception:
            pass


def scorri(page, volte=8):
    for _ in range(volte):
        page.mouse.wheel(0, 2500)
        page.wait_for_timeout(350)



# ---------------------------------------------------------------- CATEGORIE comuni ai negozi
CATEGORIE = [  # (categoria, parole chiave) — l'ordine conta: vince la prima che trova
    ("Surgelati", r"orogel|frosta|\barbi\b|lamb weston|waffle fries|italpizza|pizza ristorante|speedy pizza|carte d.or|coccole bonduelle|taccole|surgelat|roncadin|patasnella|pizzoli|bella napoli|gelat[oi]|ghiacciol|bastoncin|sofficin|findus|pizza.*(congel|surgel)|patatine.*(forno|fritt)|minestrone|cameo regina|mc ?cain"),
    ("Infanzia", r"pampers|salvapigiamin|sterilsystem|body .*mesi|omogeneizz|pannolin|mellin|plasmon|neonat|bimb|baby|latte (in polvere|di crescita|1|2|3)\b|pouch"),
    ("Animali", r"vitakraft|best friend|cat toilette|portalettiere|\bcane\b|\bcani\b|\bgatt[oi]\b|crocchette per|lettiera|per animali|pet\b|felix|purina|whiskas|friskies|sheba|gourmet gold"),
    ("Cura della persona", r"levatrucco|proteggi ?slip|filo interdentale|maschera capelli|elvive|labello|stick labbra|lipstick|leocrema|salviettine|fissan|incontinenz|\btena\b|oral.?b|asciugacapelli|shampoo|balsamo|bagnoschiuma|doccia|sapone|deodorant|dentifric|integrator|spazzolin|collutor|rasoi|schiuma da barba|gillette|crema (viso|mani|corpo)|assorbent|salvaslip|\bcotton|struccant|igiene intima|lacca|tinta|cosmet|fazzolett"),
    ("Casa e pulizia", r"vileda|spontex|panni (in )?microfibra|guanti (spontex|vileda)|\bbobina|acchiappacolor|fairy|\bpril\b|wc net|viakal|quasar|sgorga|curalavatric|bloomalcool|spray per superfici|\braid\b|tarme|assorbiumid|ariasana|biodegradabil|detersiv|ammorbid|candeggin|sgrassat|pavimenti|lavastoviglie|piatti|bucato|anticalcare|igienizz|carta igienica|carta da cucina|rotoloni|\bregina\b(?!.*(diabolica|mediterranea))|asciugatutto|scottex|tovagliol|rotoli|sacchi|pellicola|alluminio|spugn|dixan|dash|finish|coccolino|perlana|mastro lindo|detergent|svelto|lysoform|chanteclair|swiffer|insetticid|deodorante per ambient|pastiglie|capsule (lavatrice|lavastov)"),
    ("Bevande", r"bitter|fernet|sambuca|vecchia romagna|brandy|tonic|heineken|\bperoni\b|birra moretti|chardonnay|\bbrut\b|extra dry|metodo classico|cuv[eé]e|sangiovese|trebbiano|\bvini\b|succhi|santal|skipper|hydration|natural boom|erba luigia|^acqua\b|\bacqua (naturale|frizzante|minerale|tonica)|baileys|irish cream|bibit|\bcola\b|coca.?cola|pepsi|aranciata|chinotto|gassos|succo|nettare|spremut|\bt[eè] (fredd|limone|pesca)|estath|birra|\bvin[oi]\b|prosecco|spumante|pignoletto|\bdoc\b|docg|\bigt\b|rosé|rosato|lambrusco|champagne|liquor|\bamaro\b|grappa|whisky|vodka|\bgin\b|\brum\b|aperitiv|spritz|energy|sciroppo|bevanda (di|al|vegetale)|integratore salin|gatorade|powerade"),
    ("Caffè, tè e colazione", r"lipton|filtri|angelica|ciobar|vitalis|pan goccioli|caff[eè]|nescaf|twinings|\btea\b|espresso|lavazza|illy\b|kimbo|segafredo|borbone|capsul|cialde|orzo|cappuccin|\bt[eè]\b|tisan|camomill|infuso|cereali|muesli|fiocchi d|cornflakes|biscott|biscuits|fette biscott|merendin|cornett|brioche|croissant|crostatin|plumcake|marmellat|confettur|nutella|nocciolato|crema novi|skippy|crema spalmabile|miele|cacao|nesquik|pan di stelle|macine|abbracci|gocciole|oro saiwa"),
    ("Frutta e verdura", r"\bmel[ae]\b|\bpere\b|\bpera\b|banan|arance|\barancia\b|mandarin|clementin|limon|kiwi|\buva\b|frutt[ao] fresc|ananas|fragol|pesche|albicocc|\bcachi\b|melagran|avocado|insalat|lattug|rucola|spinac|zucchin|melanzan|peperon|pomodor(i|ino) (fresch|ciliegin|datterin|grappolo)|ciliegin|datterin|carot|patat[ae]\b|cipoll|aglio|finocch|sedano|cavol|broccol|verza|radicchi|funghi|champignon|zucca|carciof|legumi fresch|verdur|ortofrutt|marroni|prugne|frutta secca|noci|mandorle|nocciole|pistacch|castagn|datteri"),
    ("Carne e pesce", r"brosme|mazzancolle|trota|stoccafisso|wudy|panati|pollo|tacchino|manzo|bovino|vitell|suino|maiale|lonza|braciol|salsicc|hamburger|polpett|macinat|bistecc|fettin|cotolett|arrost|spezzatin|petto di|cosce|sovracosc|ali di|agnell|coniglio|wurstel|würstel|pesce|salmone|tonno fresc|merluzz|nasell|orata|branzin|spigol|gamber|cozze|vongol|calamar|seppi|polp[oi]|filetti di|baccal|sgombr|alici|acciugh|sardin|surimi|pepite|nuggets|cordon"),
    ("Salumi e formaggi", r"^caciocavallo|^fontal|invernizzin|camoscio d.oro|granferrari|vassoio sfizioso|prosciutt|salam(?!oia)|mortadell|speck|bresaol|coppa\b|pancett|guancial|culatell|cotechino|zampone|spalla cotta|affettat|formagg|parmigian|\bgrana\b|pecorin|gorgonzol|mozzarell|burrata|stracchin|squacquer|crescenza|ricotta|mascarpone|provol|scamorz|fontina|asiago|montasio|emmental|edamer|taleggio|caciott|fior di latte|feta|brie|camembert|philadelphia|frittata|gastronomia|rovagnati|snello|grattugiat|biraghi|galbani|galbanino|leerdammer|robiola|certosa|cacciatore|spianata|salumi|sottilett|fett[ei]n[ae] di formaggio|stracciatella di"),
    ("Latte, yogurt e uova", r"\bfage\b|\blc1\b|gran cucina|\blatte\b|yogurt|yoghurt|parmalat|alpro|planted|kefir|skyr|actimel|activia|budin|panna|burro|uova|margarin|dessert|danone|muller|müller|zymil|hipro|bevanda.*(soia|avena|mandorl|riso)"),
    ("Pane e forno", r"baguette|granetti|piadell|pan piuma|granfetta|schiocco|\bpane\b|panin|piadin|tortill|focacc|grissin|cracker|crackers|taralli|fette (tostat|integral)|pan bauletto|pancarr|bauletto|wasa|gallette|schiacciat|pinsa|pizza (fresca|margherita|bella)|basi pizza|pasta (sfoglia|brisè|frolla)"),
    ("Dolci e snack", r"tartufone|motta|\bgolia\b|scrigni|pernigotti|calendario (dell.)?avvento|calendario moschino|kit ?kat|smarties|galak|festive friends|cornet lindor|lindor|specialit[aà] novi|witor|cuneesi|marrons|mon ?ch[eé]ri|pocket coffee|reese|ritter|\bbaci\b|perugina|ricciarelli|risette|fonzies|pretz|ringo|pavesini|biscoff|frollini|granturchese|flauti|bibanesi|barrett|protein (bar|deal)|socado|pistokeddos|zuccherini|franui|happy mix|krokkies|sfizi croccanti|mini tower|milk block|cioccolat|tavolett|praline|caramell|chewing|gomme|patatine|chips|pop ?corn|snack|wafer|tort[ae]|panetton|pandoro|colomba|torron|\bdolci\b(?!.*oliv)|pasticc|tiramis|crostat|muffin|ciambell|salatini|arachidi|kinder|ferrero|snickers|nestl[eé]|twix|mars\b|lindt|milka|loacker|haribo|pringles|san carlo|amica chips"),
    ("Pasta, riso e dispensa", r"^garganelli|^gramigna|^orecchiette|^passatelli|ramen|salsa di soia|kikkoman|zafferano|eritritolo|funghetti|preparato per|pasta|pastin|spaghett|penne|fusill|rigaton|farfall|tagliatell|lasagn|tortellin|ravioli|gnocch|riso\b|risott|farin|zucchero|sale\b|olio|oliva|aceto|passata|polpa|pelati|sugo|ragù|pesto|tonno|legumi|fagiol|ceci|lenticch|piselli|mais|conserv|sottol|sottacet|olive|maionese|ketchup|senape|dado|brodo|spezie|lievito|minestr|zuppa|crema di|purè|cous ?cous|quinoa|orzo perlato|farro|barilla|de cecco|voiello|rummo|garofalo|divella|mutti|cirio|rio mare|nostromo|calv[eè]|knorr|star\b"),
    ("Non alimentari", r"^lavatric|^asciugatric|^frigo|microonde|aspirator|scopa ricaricabil|vaporell|rifinitor|stampante|\bmouse\b|tastiera|sedia|scarpiera|materasso|trapunt|piumino|plaid|copert[ae]\b|completo letto|parure|copripiumin|felpa|giubbott|gilet|camicia|jeans|\btuta\b|\bpile\b|micropile|anfibio|sneaker|polacc|pantofol|collant|slip (uomo|donna)|lego\b|mattel|hasbro|goliath|spin master|clementoni|ravensburger|v-tech|jakks|peluche|bambol|albero|\bled\b|pneumatic|lubrificant|adblue|pellet|presa multipla|duracell|varta|trolley|\bmug\b|borraccia|agenda|fotocopie|super attak|\bbike\b|abbigliam|maglia|calz|pantalon|giacca|scarpe|pigiama|intimo|lenzuol|asciugaman|tappet|cuscin|piumon|pentol|padell|tegam|bicchier|piatti in|posate|lampad|batteri[ae]|attrezz|trapano|avvitator|cacciavite|giardinaggio|da giardino|fiori|piant|vaso|giocattol|gioco|bicicl|auto\b|garage|elettrodomestic|stufa|termozeta|borsa calda|midea|air fryer|friggitrice|frullator|aspirapolvere|ferro da stiro|tv\b|cuffie|smartphone|tablet|cartoleria|quaderni|zaino|valigi|decoraz|natal|candel"),
]
PRIMA = [  # regole forti, controllate prima delle altre
    ("Non alimentari", r"^(macchina|krups|bilancia|friggitrice|microonde|lavatric|asciugatric|frigo|tv\b|smartphone|stampante|cartuccia|carta fotocopie|"
                       r"set calici|servizio piatti|bis padelle|batteria \d|seggiolino|sacchetto regalo|barbie|baby born|airbrush|carotina lavagna|"
                       r"candela|ciclamino|pantofol|scarp|calz[ae]\b|clickeez|otto il maialotto|bicchieri|cuociriso|stampo|set tavolo|giochino)|^(?!.*(pandor|panetton)).*barbie|yankee candle|mattel|hasbro|spin master|goliath"),
    ("Cura della persona", r"burro corpo|olio (gel )?corpo|olio per capelli|dentiere|detergente (solido )?viso|viso e (corpo|barba)|esfoliante|dermopurific|bastoncini (cotonati|monouso)|acqua ossigenata|^tonico|acqua micellare|olio corpo|detergente intimo|epilatore|one blade|scottonelle"),
    ("Casa e pulizia", r"lavastoviglie|viakal|vetr[oi] |panni|asciugatutto|deodorante (per )?ambient|glade|curalavatric|cura lavatric|diffusore|ambi ?pur|deodorante ambient|\bwc\b|bref\b"),
    ("Animali", r"per (cani|gatti|cane|gatto)\b|vitakraft|pedigree|best friend|purina|whiskas|friskies|sheba|felix|almo nature|monge"),
    ("Surgelati", r"algida|magnum\b(?! prosecco)|^gelato|mc ?cain|cameo regina|orogel|frosta\b"),
    ("Dolci e snack", r"(tavolett[ae]|cioccolato) (di|al) (cioccolato|latte)|schiaccianoci di cioccolato|baiocchi|cantucci|frollini|strudel|^torta(?! rustica)|caramell|cannucce|doritos|praline|torron|panetton|pandor|crema al pistacchio|barrett|stick sperlari|m&m|novibloc|tavolett[ae] .*novi|"
                      r"croccanti (salati|con fior)|tostones|tortilla avocado|limoncello melegatti|nocciolone"),
    ("Bevande", r"\bfanta\b|sprite|^monster|belt[eé]\b|santh[eè]|energade|\bsucc[oh]i?\b"),
    ("Pane e forno", r"forno di bugli|^pizza(?!.*(bella napoli|surgel|roncadin|ristorante|italpizza|speedy|air fryer|cameo))|cracker|panini per|focacc|gallette|pasta (sfoglia|bris[eèé]|fillo)|^pane\b|panini al latte|spigol[ae] bolognes|torta rustica"),
    ("Pasta, riso e dispensa", r"lievito|piatti pronti|primi piatti|paccheri|gnocch|polenta|pur[eèé] di|^preparato per (crostino|pur)|madama oliva|^pasta e |brodo|^tonno|mix mordi|giardiniera|chicche di patate|caponata|^sugo|tagliatell|funghi secchi|saikebon|balanzone|tortellon|"
                               r"pasta (fresca|ripiena|all.uovo)|^pesto|falafel|hummus|^olive(?!.*caff)|salamoia|dolcificante|^aceto|sciroppo d.(acero|agave)|mezzelune|ravioli|tortellin"),
    ("Salumi e formaggi", r"kraft|^fettine (burger|classiche|light|senza lattosio|coop)|mortadella|^salame|bresaola|piccante formaggio|fettine formaggio|^pecorino"),
    ("Carne e pesce", r"insalata di mare|antipasto di mare|reparto pescheri|grigliata di pollo|garden gourmet|di bovino|bovino adulto|scottona|panati aia|^salmone|^medaglioni di merluzzo"),
    ("Frutta e verdura", r"caldarroste"),
    ("Latte, yogurt e uova", r"yosoi|fr[uù]ttol|kefir(?!.*certosa)"),
    ("Caffè, tè e colazione", r"bevanda al cacao|granola|porridge|fiordifrutta"),
]
_CAT_RE = [(c, re.compile(r, re.I)) for c, r in PRIMA + CATEGORIE]
HINT = {  # categorie dei siti -> categorie comuni (quando il nome non basta)
    "cura della persona": "Cura della persona", "igiene della casa": "Casa e pulizia", "bevande": "Bevande",
    "per i nostri piccoli amici": "Animali", "prodotti infanzia": "Infanzia", "casa": "Non alimentari",
    "abbigliamento e accessori": "Non alimentari", "tempo libero": "Non alimentari",
    "multimedia / tecnologia": "Non alimentari", "surgelati": "Surgelati", "ortofrutta": "Frutta e verdura",
    "macelleria": "Carne e pesce", "pescheria": "Carne e pesce", "gastronomia": "Salumi e formaggi",
    "salumeria": "Salumi e formaggi", "latticini": "Latte, yogurt e uova", "panetteria": "Pane e forno",
    "forno": "Pane e forno", "drogheria": "Pasta, riso e dispensa", "dispensa": "Pasta, riso e dispensa",
    "freschi": "Altri freschi", "freschissimi": "Altri freschi", "non food": "Non alimentari",
}
FORTI = {"Cura della persona", "Casa e pulizia", "Animali", "Infanzia", "Non alimentari"}


def categoria(nome, dettaglio="", suggerimento=""):
    """Assegna una categoria comune a tutti i negozi, dal nome del prodotto e dall'indicazione del sito."""
    h = HINT.get((suggerimento or "").strip().lower())
    if h in FORTI:
        return h
    for testo in (nome, f"{nome} {dettaglio}"):  # prima il solo nome, poi anche la descrizione
        for c, rx in _CAT_RE:
            if rx.search(testo):
                if c == "Non alimentari" and suggerimento and h not in (None, "Non alimentari"):
                    continue
                return c
    if suggerimento:  # es. categoria Lidl "Formaggi, latticini e uova"
        for c, rx in _CAT_RE:
            if rx.search(suggerimento):
                return c
    return h or "Altro"


# ---------------------------------------------------------------- LIDL
def lidl(ctx, n):
    page = ctx.new_page()
    page.goto(n["home"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2500)
    rifiuta_cookie(page)
    links = page.eval_on_selector_all(
        "a[href*='/c/store/']", "els => [...new Set(els.map(a => a.href.split('?')[0].split('#')[0]))]")
    links = links[: n.get("max_pagine", 25)]
    log(f"  Lidl: {len(links)} pagine offerte")
    offerte, visti = [], set()
    for url in links:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            scorri(page, 6)
            raw = page.eval_on_selector_all(
                "[data-grid-data]", "els => els.map(e => e.getAttribute('data-grid-data'))")
        except Exception as e:
            log("   pagina saltata", url, e)
            continue
        campagna = url.rstrip("/").split("/")[-2]
        campagna = re.sub(r"-kw-\d+-\d+$", "", campagna).replace("-", " ").capitalize()
        for r in raw:
            try:
                d = json.loads(r)
            except Exception:
                continue
            nome = d.get("fullTitle") or d.get("title")
            rp = d.get("regionsPrices") or {}
            cp = (next(iter(rp.values()), {}) or {}).get("currentPrice") or {}
            p = prezzo(cp.get("price")) or prezzo((d.get("price") or {}).get("price"))
            if not nome or not p:
                continue
            key = (nome.lower(), p)
            if key in visti:
                continue
            visti.add(key)
            disc = cp.get("discount") or {}
            img = d.get("image")
            if not img:
                il = d.get("imageList_V1") or d.get("imageList") or []
                img = il[0].get("image") if il and isinstance(il[0], dict) else None
            link = d.get("canonicalUrl") or d.get("canonicalPath") or ""
            if link.startswith("/"):
                link = "https://www.lidl.it" + link
            offerte.append({
                "id": "lidl-" + uid(nome, p, cp.get("endDate")),
                "negozio": "lidl",
                "nome": bel_nome(d.get("title") or nome),
                "marca": bel_nome(((d.get("brand") or {}).get("name")) or ""),
                "dettaglio": ((cp.get("packaging") or {}).get("text")) or "",
                "unitario": ((cp.get("basePrice") or {}).get("text")) or "",
                "prezzo": p,
                "prezzo_prima": prezzo(cp.get("oldPrice") or disc.get("deletedPrice")),
                "sconto": disc.get("discountText") or "",
                "categoria": categoria(d.get("title") or nome, (cp.get("packaging") or {}).get("text") or "",
                                       ((d.get("keyfacts") or {}).get("wonCategoryPrimary") or "").split("/")[-2:][0]
                                       if d.get("category") == "Food" else "non food"),
                "nota": campagna + (" · Lidl Plus" if "plus" in campagna.lower() else ""),
                "immagine": img,
                "link": link,
                "dal": iso(cp.get("startDate") or d.get("storeStartDate")),
                "al": iso(cp.get("endDate") or d.get("storeEndDate")),
            })
    page.close()
    return offerte


# ---------------------------------------------------------------- COOP
def coop(ctx, n):
    base = "https://svdgt.coopalleanza3-0.it/apim"
    page = ctx.new_page()
    # il codice del negozio per i servizi Coop: se non è in negozi.json lo ricavo dalle chiamate della pagina
    chiamate = []
    page.on("request", lambda r: chiamate.append(r.url) if "/apim/" in r.url else None)
    page.goto(n["pagina_negozio"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(2000)
    rifiuta_cookie(page)
    if not n.get("codice_negozio"):
        scorri(page, 4)
        page.wait_for_timeout(3000)
        trovati = [m.group(1) for u in chiamate for m in [re.search(r"/apim/(?:leaflets|[A-Za-z0-9]+)/(\d{3,5})(?:[/?]|$)", u)] if m]
        if not trovati:
            trovati = re.findall(r"/apim/leaflets/(\d{3,5})", page.content())
        if not trovati:
            raise RuntimeError("codice del negozio Coop non trovato nella pagina; chiamate viste: " + " ".join(chiamate[:8]))
        n["codice_negozio"] = max(set(trovati), key=trovati.count)
        log(f"  {n['nome']}: codice negozio ricavato dalla pagina = {n['codice_negozio']}")
    code = n["codice_negozio"]

    def get(url):
        r = ctx.request.get(url, headers={"Referer": n["pagina_negozio"],
                                          "Accept": "application/json"}, timeout=60000)
        if not r.ok:
            raise RuntimeError(f"HTTP {r.status} su {url}")
        return r.json()

    leaflets = get(f"{base}/leaflets/{code}").get("leaflets", [])
    log(f"  {n['nome']}: {len(leaflets)} volantini")
    offerte, visti = [], set()
    for lf in leaflets:
        lid, titolo = lf["id"], lf.get("titolo") or ""
        try:
            cats = {c["code"]: c["descrizione"] for c in
                    get(f"{base}/{lid}/{code}/categories").get("categories", [])}
        except Exception:
            cats = {}
        try:   # un volantino senza elenco prodotti (es. cataloghi) non deve bloccare gli altri
            promos = get(f"{base}/{lid}/{code}/promos?").get("promos", [])
        except Exception as e:
            log(f"   {titolo}: elenco prodotti non disponibile ({e}), salto questo volantino")
            continue
        log(f"   {titolo}: {len(promos)} prodotti")
        for pr in promos:
            testi = []
            for k in ("DXTop", "DXBottom", "CXTop", "CXBottom", "SXTop", "SXBottom"):
                testi += [t for t in ((pr.get(k) or {}).get("txt") or []) if t]
            vecchio = next((prezzo(t) for t in testi if t.strip().startswith("~")), None)
            p = next((prezzo(t) for t in testi
                      if "~" not in t and " al " not in t and "/" not in t and prezzo(t)), None)
            unit = next((t for t in testi if " al " in t or "/kg" in t or "/l" in t), "")
            sconto = next((t for t in testi if re.search(r"-\s?\d+\s?%|\dx\d|sconto", t, re.I)), "")
            nome = pr.get("desc_promo")
            if not nome or not p:
                continue
            key = (nome.lower(), p, lid)
            if key in visti:
                continue
            visti.add(key)
            offerte.append({
                "id": n["id"] + "-" + uid(pr.get("id"), lid),
                "negozio": n["id"],
                "nome": bel_nome(nome),
                "marca": bel_nome(pr.get("brand") or ""),
                "dettaglio": " · ".join(x for x in [pr.get("desc_promo2"), pr.get("desc_multi")] if x),
                "unitario": unit,
                "prezzo": p,
                "prezzo_prima": vecchio,
                "sconto": sconto.strip(),
                "categoria": categoria(nome, pr.get("desc_promo2") or "", cats.get(pr.get("categoryCode"), "")),
                "nota": titolo + (" · " + pr["desc_promo3"] if pr.get("desc_promo3") else ""),
                "immagine": pr.get("img"),
                "link": lf.get("url"),
                "dal": iso(lf.get("valido_da")),
                "al": iso(lf.get("valido_a")),
            })
    page.close()
    return offerte


# ---------------------------------------------------------------- CONAD (PDF)
RE_PREZZO = re.compile(r"^(?:€\s*)?(\d{1,3})\s?[,.]\s?(\d{2})\s*€?$")


RE_BADGE = re.compile(r"^(SOTTO ?COSTO|SOTTO|COSTO|SOLO|OFFERTA|NOVIT[AÀ]|SCONTO.*|GRATIS|CONVIENE|PREZZO.*|PREZZI.*|"
                      r"BASSI E FISSI|N°.*|.*PEZZI DISPONIBILI.*|A PARTIRE DA|IN PI[UÙ]|OGNI|"
                      r"SCOPRI.*|DAL .*|FINO AL .*|SOLO PER .*|CARTA .*|€|SOLO TITOLARI.*|TITOLARI.*|ALL.ETTO|AL KG|IL TUO VOLANTINO|VIENI SU.*|SEGUICI.*|WHATSAPP.*|SCARICA.*|APP .*)$")
RE_BADGE_IN = re.compile(r"\s*\b(SOTTO ?COSTO|NOVIT[AÀ]|SOLO TITOLARI( CARTA)?)\b\s*", re.I)


def _badge(t):
    return bool(RE_BADGE.match(t.strip().upper()))


def _maiuscolo(t):
    l = [c for c in t if c.isalpha()]
    return len(l) >= 3 and sum(c.isupper() for c in l) / len(l) > 0.8


def _testo_pdf(pdf_bytes):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    return [set(_parole(pg.get_text())) for pg in fitz.open(stream=pdf_bytes, filetype="pdf")]


def salva_pagine_pdf(pdf_bytes, neg, vid):
    """Pagine di un volantino PDF salvate come immagini da sfogliare (come quelle scaricate dagli altri siti)."""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    from PIL import Image
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    cart = VOL_DIR / neg / re.sub(r"[^A-Za-z0-9_-]", "", vid)
    nomi = [f"{i + 1:02d}.jpg" for i in range(len(doc))]
    mark = cart / ".versione"
    if cart.exists() and all((cart / x).exists() for x in nomi) and mark.exists() and mark.read_text().strip() == VOL_VER:
        return [f"data/vol/{neg}/{cart.name}/{x}" for x in nomi]
    tmp = cart.with_name(cart.name + "_new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for pg, nome in zip(doc, nomi):
        z = min(4.0, VOL_LARGH * 1.6 / pg.rect.width)   # un po' più grande, poi _salva_jpg la riduce bene
        pix = pg.get_pixmap(matrix=fitz.Matrix(z, z), alpha=False)
        _salva_jpg(Image.frombytes("RGB", (pix.width, pix.height), pix.samples), tmp / nome)
    mark_tmp = tmp / ".versione"
    mark_tmp.write_text(VOL_VER)
    shutil.rmtree(cart, ignore_errors=True)
    tmp.rename(cart)
    log(f"   create {len(nomi)} pagine da sfogliare in {cart.relative_to(ROOT)}")
    return [f"data/vol/{neg}/{cart.name}/{x}" for x in nomi]


_CONAD_VOL = {}   # negozio -> volantini Conad con le pagine create dal PDF


def conad_pdf(pdf_bytes, flyer, img_out):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    offerte, visti = [], set()
    for pno, page in enumerate(doc):
        W, H = page.rect.width, page.rect.height
        righe = []
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                t = unicodedata.normalize("NFKC", "".join(s["text"] for s in ln["spans"])).strip()
                t = re.sub(r"(ff|fi|fl) (?=[a-zà-ù])", r"\1", t)
                if not t:
                    continue
                size = max(s["size"] for s in ln["spans"])
                righe.append({"t": t, "size": size, "bbox": fitz.Rect(ln["bbox"]), "blk": id(b)})
        # prezzi principali = numeri tipo 1,39 con font grande
        cand = [r for r in righe if RE_PREZZO.match(r["t"].replace(" ", ""))]
        if not cand:
            continue
        soglia = max(r["size"] for r in cand) * 0.45
        prezzi = [r for r in cand if r["size"] >= soglia]
        nomi = [r for r in righe if _maiuscolo(r["t"]) and not _badge(r["t"])
                and not re.search(r"\d+[,.]\d{2}", r["t"])
                and r["size"] < max(p["size"] for p in prezzi) and len(r["t"]) <= 60]
        immagini = [fitz.Rect(i["bbox"]) & page.rect for i in page.get_image_info()
                    if (fitz.Rect(i["bbox"]) & page.rect).get_area() > 0.004 * W * H
                    and (fitz.Rect(i["bbox"]) & page.rect).get_area() < 0.5 * W * H]
        # riquadri dei prodotti: rettangoli colorati disegnati nel PDF (uno per prodotto)
        riquadri = []
        for dr in page.get_drawings():
            R = dr.get("rect")
            if R is not None and dr.get("fill") is not None and 0.08 * W < R.width < 0.7 * W \
                    and 0.08 * H < R.height < 0.75 * H:
                riquadri.append(fitz.Rect(R))
        centri = [fitz.Point((q["bbox"].x0 + q["bbox"].x1) / 2, (q["bbox"].y0 + q["bbox"].y1) / 2) for q in prezzi]
        pezzi = [fitz.Rect(i["bbox"]) & page.rect for i in page.get_image_info()]
        pezzi = [I for I in pezzi if 0.0008 * W * H < I.get_area() < 0.3 * W * H
                 and sum(I.contains(c) for c in centri) == 0]

        def costo(I, q):
            Q = q["bbox"]
            if min(I.y1, Q.y1 + 0.05 * H) - max(I.y0, Q.y0 - 0.3 * H) <= 0:
                return 1e9  # nessuna sovrapposizione verticale con la zona del prodotto
            if I.x1 <= Q.x1 + 2:  # foto a sinistra del prezzo (o sopra): caso normale
                return max(0.0, Q.x0 - I.x1 - 0.12 * W) + abs((I.y0 + I.y1) / 2 - (Q.y0 + Q.y1) / 2) * 0.2
            return (I.x0 - Q.x1) + 0.15 * W
        proprietario = []
        for I in pezzi:
            q = min(prezzi, key=lambda q: costo(I, q))
            if costo(I, q) < 0.2 * W:
                proprietario.append((I, q))
        for pr in prezzi:
            P = pr["bbox"]
            pc = fitz.Point((P.x0 + P.x1) / 2, (P.y0 + P.y1) / 2)
            dentro = [R for R in riquadri if R.contains(pc)]
            tile = min(dentro, key=lambda R: R.get_area()) if dentro else None
            # nome: righe maiuscole sopra al prezzo e vicine
            vicine = []
            for r in nomi:
                R = r["bbox"]
                if R.y0 > P.y1 + 4:  # sotto al prezzo: no
                    continue
                if tile is not None and not tile.contains(fitz.Point((R.x0 + R.x1) / 2, (R.y0 + R.y1) / 2)):
                    continue  # testo di un altro riquadro
                dy = P.y0 - R.y1
                dx = abs((R.x0 + R.x1) / 2 - pc.x)
                if dy > 0.30 * H or dx > 0.30 * W:
                    continue
                vicine.append((dy + dx * 1.3, r))
            if not vicine:
                continue
            vicine.sort(key=lambda x: x[0])
            primo = vicine[0][1]
            gruppo = sorted([r for _, r in vicine
                             if abs(r["bbox"].x0 - primo["bbox"].x0) < 40
                             and abs(r["bbox"].y0 - primo["bbox"].y0) < 60],
                            key=lambda r: r["bbox"].y0)
            nome = " ".join(r["t"] for r in gruppo)
            nome = RE_BADGE_IN.sub(" ", nome)
            mrep = re.match(r"^REPARTO (\S+)\s+", nome, flags=re.I)
            reparto = mrep.group(1) if mrep else ""
            nome = re.sub(r"^REPARTO \S+\s+", "", nome, flags=re.I)
            if re.search(r"VOLANTINO|PAGIN", nome, re.I) or re.fullmatch(r"(?i)all.etto|al kg|solo|titolari", nome):
                continue
            nome = re.sub(r"\s+", " ", nome).strip(" ,.-")
            if len(nome) < 4:
                continue
            p = prezzo(pr["t"])
            key = (nome.lower(), p)
            if key in visti:
                continue
            visti.add(key)
            # dettaglio (es. "500 g") e prezzo al kg: righe minuscole subito sotto al nome
            ultimo = gruppo[-1]["bbox"]
            sotto = [r["t"] for r in sorted(righe, key=lambda r: r["bbox"].y0)
                     if -3 <= r["bbox"].y0 - ultimo.y1 < 45
                     and abs(r["bbox"].x1 - ultimo.x1) < 60 and not _maiuscolo(r["t"]) and not _badge(r["t"])
                     and re.search(r"[a-zà-ù]{2}", r["t"]) and not RE_PREZZO.match(r["t"].replace(" ", ""))]
            dett = " ".join(sotto[:3])[:90]
            # vicino al prezzo: prezzo barrato (sopra), sconto % e prezzo al kg/l (sotto)
            intorno = [r for r in righe if r is not pr and abs((r["bbox"].x0 + r["bbox"].x1) / 2 - pc.x) < 0.18 * W
                       and -0.09 * H < r["bbox"].y0 - P.y0 < 0.09 * H]
            vecchio = None
            for r in sorted(intorno, key=lambda r: abs(r["bbox"].y1 - P.y0)):
                if r["bbox"].y1 <= P.y0 + 6 and r["size"] < pr["size"] * 0.7 and re.search(r"\d+[,.]\d{2}", r["t"]) \
                        and "%" not in r["t"] and " al " not in r["t"]:
                    v = prezzo(r["t"])
                    if v and v > prezzo(pr["t"]):
                        vecchio = v
                        break
            sc = next((r["t"] for r in intorno if re.search(r"-\s?\d+([,.]\d+)?\s?%", r["t"])), "")
            m = re.search(r"-\s?(\d+)(?:[,.](\d+))?\s?%", sc)
            sconto = f"-{round(float(m.group(1) + '.' + (m.group(2) or '0')))}%" if m else ""
            if m:  # lo sconto % stampato è il dato più affidabile per ricavare il prezzo pieno
                pct = float(m.group(1) + "." + (m.group(2) or "0"))
                if 0 < pct < 90:
                    calcolato = round(prezzo(pr["t"]) / (1 - pct / 100), 2)
                    if not vecchio or abs(vecchio - calcolato) > 0.05:
                        vecchio = calcolato
            elif vecchio and vecchio > prezzo(pr["t"]) * 3:
                vecchio = None
            unit = next((r["t"] for r in intorno if re.search(r"\bal (kg|l|lt|litro|pz)\b|/kg|/l\b", r["t"], re.I)), "")
            # foto: il riquadro del prodotto; se manca (o contiene solo il prezzo) i pezzi di foto
            # "di proprietà" di questo prezzo, cioè subito a sinistra/sopra del suo testo
            T = gruppo[0]["bbox"] | P
            miei = [I for I, q in proprietario if q is pr]
            clip = None
            if tile is not None:
                coperto = sum((I & tile).get_area() for I in pezzi) / max(tile.get_area(), 1)
                clip = tile if coperto >= 0.12 else None
                T = tile if clip is None else T
            if clip is None and miei:
                unione = T
                for I in sorted(miei, key=lambda I: -I.get_area()):
                    if (unione | I).width < 0.5 * W and (unione | I).height < 0.6 * H:
                        unione = unione | I
                clip = (unione & page.rect) if unione != T else None
            if clip is None:
                clip = tile or (fitz.Rect(min(gruppo[0]["bbox"].x0, P.x0) - 20, gruppo[0]["bbox"].y0 - 0.12 * H,
                                          max(P.x1, gruppo[0]["bbox"].x1) + 20, P.y1 + 10) & page.rect)
            # riquadro toccabile nello sfogliatore: il riquadro colorato, oppure foto + nome + prezzo
            Z = (tile if tile is not None else (clip | gruppo[0]["bbox"] | P)) & page.rect
            box = [round(Z.x0 / W * 100, 1), round(Z.y0 / H * 100, 1), round(Z.width / W * 100, 1), round(Z.height / H * 100, 1)]
            img_url = None
            try:
                zoom = min(3.0, 420 / max(clip.width, 1))
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip)
                nomefile = uid(flyer.get("flyerCode"), nome, p) + ".jpg"
                pix.save(str(img_out / nomefile), jpg_quality=78)
                img_url = f"data/img/conad/{nomefile}"
            except Exception as e:
                log("    foto non salvata:", e)
            offerte.append({
                "id": "conad-" + uid(flyer.get("flyerCode"), nome, p),
                "negozio": "conad",
                "nome": bel_nome(nome),
                "marca": "",
                "dettaglio": dett,
                "unitario": unit,
                "prezzo": p,
                "prezzo_prima": vecchio,
                "sconto": sconto,
                "categoria": categoria(nome, dett, reparto),
                "nota": bel_nome(flyer.get("title") or "") + f" · pag. {pno + 1}",
                "immagine": img_url,
                "link": flyer.get("pdfUrl"),
                "dal": iso(flyer.get("validFrom")),
                "al": iso(flyer.get("validTo")),
                "vol": re.sub(r"[^A-Za-z0-9_-]", "", str(flyer.get("flyerCode") or "")),
                "pg": pno,
                "box": box,
            })
    return offerte


def conad(ctx, n):
    page = ctx.new_page()
    page.goto(n["pagina_negozio"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    rifiuta_cookie(page)
    scorri(page, 6)
    flyers = []
    for raw in page.eval_on_selector_all("[data-flyer]", "els => els.map(e => e.getAttribute('data-flyer'))"):
        try:
            flyers.append(json.loads(raw))
        except Exception:
            pass
    # altri volantini del negozio presenti come link
    links = page.eval_on_selector_all("a[href*='/volantini/']", "els => [...new Set(els.map(a => a.href))]")
    for url in links[:8]:
        if any(f.get("slug", "") in url for f in flyers):
            continue
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            for raw in page.eval_on_selector_all("[data-flyer]", "els => els.map(e => e.getAttribute('data-flyer'))"):
                try:
                    flyers.append(json.loads(raw))
                except Exception:
                    pass
        except Exception:
            pass
    page.close()
    escl = [e.upper() for e in n.get("escludi_titoli", [])]
    unici = {}
    for f in flyers:
        tit = (f.get("title") or f.get("feTitle") or "").upper()
        if not f.get("pdfUrl") or any(e in tit for e in escl):
            continue
        unici[f.get("flyerCode") or f["pdfUrl"]] = f
    log(f"  Conad: {len(unici)} volantini da leggere")
    img_out = IMG_DIR / "conad_new"
    shutil.rmtree(img_out, ignore_errors=True)
    img_out.mkdir(parents=True)
    offerte = []
    for f in unici.values():
        r = ctx.request.get(f["pdfUrl"], timeout=120000, headers={"Referer": n["pagina_negozio"]})
        if not r.ok:
            log("   PDF non scaricato", r.status, f["pdfUrl"])
            continue
        o = conad_pdf(r.body(), f, img_out)
        log(f"   {f.get('title')}: {len(o)} prodotti")
        offerte += o
        try:  # pagine da sfogliare nell'app, create dal PDF
            vid = str(f.get("flyerCode") or uid(f["pdfUrl"]))
            pag = salva_pagine_pdf(r.body(), "conad", vid)
            _CONAD_VOL.setdefault(n["id"], []).append({
                "url": f["pdfUrl"], "nome": bel_nome(f.get("title") or ""), "dal": iso(f.get("validFrom")),
                "al": iso(f.get("validTo")), "n": len(o), "pagine": pag})
        except Exception as e:
            log(f"   pagine Conad non create: {e}")
    if len(offerte) >= MIN_OFFERTE:
        shutil.rmtree(IMG_DIR / "conad", ignore_errors=True)
        img_out.rename(IMG_DIR / "conad")
    else:
        shutil.rmtree(img_out, ignore_errors=True)
    return offerte


def _salva_jpg(im, dest):
    im = im.convert("RGB")
    if im.width > VOL_LARGH:
        im = im.resize((VOL_LARGH, round(im.height * VOL_LARGH / im.width)), 1)  # 1 = LANCZOS
    # non progressivo: su iPhone si decodifica in un colpo solo, più veloce da sfogliare
    im.save(dest, "JPEG", quality=VOL_QUAL, optimize=True)


def salva_pagine(ctx, neg, vid, urls, referer=""):
    """Scarica le pagine di un volantino in data/vol/<negozio>/<id>/NN.jpg, ridotte e compresse.
    Se il volantino era già stato scaricato non lo riscarica (così GitHub non si riempie)."""
    from PIL import Image
    cart = VOL_DIR / neg / re.sub(r"[^A-Za-z0-9_-]", "", vid)
    nomi = [f"{i + 1:02d}.jpg" for i in range(len(urls))]
    if cart.exists() and all((cart / x).exists() for x in nomi):
        mark = cart / ".versione"
        if not mark.exists() or mark.read_text().strip() != VOL_VER:
            for x in nomi:  # ricomprime le pagine già salvate senza riscaricarle
                _salva_jpg(Image.open(cart / x), cart / x)
            mark.write_text(VOL_VER)
            log(f"   ricompresse {len(nomi)} pagine in {cart.relative_to(ROOT)}")
        return [f"data/vol/{neg}/{cart.name}/{x}" for x in nomi]
    tmp = cart.with_name(cart.name + "_new")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    for url, nome in zip(urls, nomi):
        r = ctx.request.get(url, timeout=60000, headers={"Referer": referer} if referer else {})
        if not r.ok:
            raise RuntimeError(f"pagina non scaricata HTTP {r.status}")
        _salva_jpg(Image.open(io.BytesIO(r.body())), tmp / nome)
    (tmp / ".versione").write_text(VOL_VER)
    shutil.rmtree(cart, ignore_errors=True)
    tmp.rename(cart)
    log(f"   scaricate {len(urls)} pagine in {cart.relative_to(ROOT)}")
    return [f"data/vol/{neg}/{cart.name}/{x}" for x in nomi]


_PAGINE_KW = {}   # negozio -> {id volantino: {dal, al, titolo?, kw: [parole di ogni pagina]}}


def _parole(t):
    t = unicodedata.normalize("NFKD", (t or "").lower()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", t).split()


def pagine_offerte(offerte, volantini, nome="Lidl"):
    """Per ogni offerta trova la pagina del volantino in cui compare (confrontando le parole).
    Serve all'app per mostrare "i prodotti di questa pagina" mentre si sfoglia."""
    trovate = 0
    for o in offerte:
        t = list(dict.fromkeys(w for w in _parole(f"{o.get('nome', '')} {o.get('marca') or ''}") if len(w) >= 3))
        if not t:
            continue
        # se il volantino ha un titolo, solo le offerte di quel volantino (Coop: la nota inizia col titolo)
        vv = {k: f for k, f in volantini.items()
              if not f.get("titolo") or (o.get("nota") or "").lower().startswith(f["titolo"].lower())}
        # prima i volantini con date compatibili con l'offerta, poi gli altri
        cand = sorted(vv.items(), key=lambda kv: not (
            (not o.get("al") or o["al"] >= kv[1]["dal"]) and (not o.get("dal") or o["dal"] <= kv[1]["al"])))
        best = (0, 0, None, None)
        for fid, f in cand:
            for i, kw in enumerate(f["kw"]):
                m = sum(1 for w in t if w in kw)
                if (m / len(t), m) > best[:2]:
                    best = (m / len(t), m, fid, i)
        if best[0] >= 0.6:
            o.update(vol=best[2], pg=best[3])
            trovate += 1
    log(f"  {nome}: {trovate}/{len(offerte)} offerte collegate a una pagina del volantino")


def lidl_volantini(ctx, n):
    """Volantini settimanali Lidl: link diretto e pagine da sfogliare nell'app."""
    page = ctx.new_page()
    try:
        page.goto(n["volantino"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        ids = page.eval_on_selector_all(
            "[id^='flyer-']",
            "els => els.filter(e => /settimanal/i.test(e.textContent)).map(e => e.id.slice(6))")
        volantini = []
        for fid in dict.fromkeys(ids):
            if not re.fullmatch(r"[0-9a-f-]{36}", fid):
                continue
            r = page.request.get(f"https://endpoints.leaflets.schwarz/v4/flyer?flyer_identifier={fid}&region_id=0",
                                 timeout=30000)
            if not r.ok:
                continue
            f = (r.json() or {}).get("flyer") or {}
            if not f.get("flyerUrlAbsolute"):
                continue
            v = {"url": f["flyerUrlAbsolute"], "nome": f.get("name") or "",
                 "dal": f.get("offerStartDate") or f.get("startDate") or "",
                 "al": f.get("offerEndDate") or f.get("endDate") or "", "n": 0}
            pg = [p for p in (f.get("pages") or []) if p.get("zoom") or p.get("image")]
            _PAGINE_KW.setdefault(n["id"], {})[re.sub(r"[^A-Za-z0-9_-]", "", fid)] = {
                "dal": v["dal"][:10], "al": v["al"][:10],
                "kw": [set(_parole(f"{p.get('keyWords') or ''} {p.get('altText') or ''}")) for p in pg]}
            try:
                v["pagine"] = salva_pagine(ctx, "lidl", fid, [p.get("zoom") or p["image"] for p in pg])
            except Exception as e:
                log(f"   pagine Lidl non scaricate: {e}")
            volantini.append(v)
        log(f"  Lidl: {len(volantini)} volantini settimanali")
        return volantini
    finally:
        page.close()


def coop_volantini(ctx, n):
    """Volantini Coop del negozio: link e, se sfogliabili, pagine da sfogliare nell'app."""
    code, base = n["codice_negozio"], "https://svdgt.coopalleanza3-0.it/apim"
    hdr = {"Referer": n["pagina_negozio"], "Accept": "application/json"}
    r = ctx.request.get(f"{base}/leaflets/{code}", headers=hdr, timeout=60000)
    if not r.ok:
        raise RuntimeError(f"HTTP {r.status}")
    volantini = []
    for lf in r.json().get("leaflets", []):
        v = {"url": lf.get("url") or n["volantino"], "nome": lf.get("titolo") or "",
             "dal": iso(lf.get("valido_da")), "al": iso(lf.get("valido_a")), "n": 0}
        if lf.get("sfogliabile"):
            try:
                s = ctx.request.get(f"{base}/{lf['id']}/{code}/sfogliabile", headers=hdr, timeout=60000).json()
                urls = [p["path"] for p in sorted(s.get("pages", []), key=lambda p: p.get("number", 0)) if p.get("path")]
                if urls:
                    v["pagine"] = salva_pagine(ctx, n["id"], lf["id"], urls, n["pagina_negozio"])
                    try:  # parole di ogni pagina, per sapere in che pagina sta ogni offerta
                        kw = _testo_pdf(ctx.request.get(s["pdf_path"], headers=hdr, timeout=120000).body())
                        if len(kw) == len(urls):
                            _PAGINE_KW.setdefault(n["id"], {})[re.sub(r"[^A-Za-z0-9_-]", "", str(lf["id"]))] = {
                                "dal": v["dal"], "al": v["al"], "titolo": v["nome"], "kw": kw}
                    except Exception as e:
                        log(f"   testo del PDF Coop non letto ({v['nome']}): {e}")
            except Exception as e:
                log(f"   pagine Coop non scaricate ({v['nome']}): {e}")
        volantini.append(v)
    log(f"  {n['nome']}: {len(volantini)} volantini ({sum(1 for v in volantini if v.get('pagine'))} sfogliabili)")
    return volantini


# ---------------------------------------------------------------- CARREFOUR (sito ufficiale)
# Tutto il lavoro sul sito si fa DENTRO la pagina del negozio (scraper/carrefour.js), come un
# browser normale: così passa anche la protezione anti-robot del sito.
_CARREFOUR = {}   # risultato letto una volta sola, usato sia per le offerte sia per le pagine


def _carrefour_dati(ctx, n):
    if n["id"] in _CARREFOUR:
        return _CARREFOUR[n["id"]]
    page = ctx.new_page()
    try:
        # il primo accesso a volte viene fermato dal controllo anti-robot, i successivi passano:
        # si riprova fino a 4 volte ricaricando la pagina
        for tentativo in range(4):
            try:
                page.goto(n["volantino"], wait_until="domcontentloaded", timeout=90000)
            except Exception as e:
                log(f"   tentativo {tentativo + 1}: {e}")
            for _ in range(20):  # aspetta fino a 30 secondi che il controllo si risolva da solo
                try:
                    if "volantino" in page.title().lower():
                        break
                except Exception:
                    pass
                page.wait_for_timeout(1500)
            else:
                log(f"   tentativo {tentativo + 1}: pagina bloccata, riprovo")
                page.wait_for_timeout(5000)
                continue
            break
        else:
            raise RuntimeError("il sito Carrefour ha bloccato lo scaricamento automatico (controllo anti-robot)")
        page.wait_for_timeout(1500)
        rifiuta_cookie(page)
        js = (ROOT / "scraper" / "carrefour.js").read_text(encoding="utf-8")
        js = "\n".join(r for r in js.splitlines() if not r.lstrip().startswith("//"))
        # anche dopo aver passato il controllo, a volte le richieste delle offerte vengono respinte:
        # se arrivano volantini senza nessuna offerta si aspetta e si riprova (fino a 3 volte)
        for giro in range(3):
            dati = page.evaluate(js, {"escludi": n.get("escludi_titoli", "catalogo|payback|punti"),
                                      "senzaOfferte": bool(n.get("solo_volantino"))})
            vv = dati.get("volantini", [])
            if not vv or n.get("solo_volantino") or any(v.get("offerte") for v in vv):
                break
            errori = "; ".join(sorted({str(v.get("errOfferte") or v.get("errPagine") or "nessuna offerta")[:80] for v in vv}))
            log(f"   giro {giro + 1}: {len(vv)} volantini ma 0 offerte ({errori}), riprovo tra 20 secondi")
            page.wait_for_timeout(20000)
            try:
                page.reload(wait_until="domcontentloaded", timeout=90000)
                page.wait_for_timeout(3000)
            except Exception:
                pass
        # ultima strada: aprire davvero la pagina delle offerte di ogni volantino (come farebbe una persona)
        vv = dati.get("volantini", [])
        if vv and not n.get("solo_volantino") and not any(v.get("offerte") for v in vv):
            base_url = n["volantino"].rstrip("/")
            store_path = re.sub(r"^https?://[^/]+", "", base_url)
            for v in vv:
                try:
                    page.goto(f"{base_url}/x/{v['id']}?label=all", wait_until="domcontentloaded", timeout=90000)
                    for _ in range(20):
                        if page.query_selector('[data-component="flyerSearchComponent"]'):
                            break
                        page.wait_for_timeout(1500)
                    r = page.evaluate(js, {"escludi": ".^", "storeId": dati.get("storeId", ""), "storePath": store_path,
                                           "schede": [{k: v.get(k) for k in ("id", "titolo", "validita", "url")}]})
                    nuove = (r.get("volantini") or [{}])[0].get("offerte") or []
                    v["offerte"] = nuove
                    log(f"   {v['titolo']}: {len(nuove)} offerte lette aprendo la pagina delle offerte"
                        + (f" ({r['volantini'][0].get('errOfferte')})" if not nuove and r.get("volantini") else ""))
                except Exception as e:
                    log(f"   {v.get('titolo')}: pagina delle offerte non letta ({e})")
    finally:
        page.close()
    _CARREFOUR[n["id"]] = dati
    return dati


def _date_carrefour(testo):
    """'dal 6/11 al 15/11' -> ('2026-11-06', '2026-11-15'), con l'anno giusto anche a cavallo di capodanno."""
    oggi = datetime.now(ZoneInfo("Europe/Rome")).date()
    def d(g, m):
        anno = oggi.year + (1 if m < oggi.month - 6 else -1 if m > oggi.month + 6 else 0)
        return f"{anno}-{m:02d}-{g:02d}"
    t = re.findall(r"(\d{1,2})/(\d{1,2})", testo or "")
    dal = d(int(t[0][0]), int(t[0][1])) if t else None
    al = d(int(t[-1][0]), int(t[-1][1])) if len(t) > 1 else None
    if dal and al and al < dal:  # es. dal 20/12 al 6/01
        al = f"{int(al[:4]) + 1}{al[4:]}"
    return dal, al


def carrefour(ctx, n):
    dati = _carrefour_dati(ctx, n)
    offerte, visti = [], set()
    for v in dati.get("volantini", []):
        dal, al = _date_carrefour(v.get("validita"))
        # dove sta ogni prodotto nelle pagine (per toccarlo nello sfogliatore dell'app)
        nums = [int(m.group(1)) for u in v.get("pagine", []) for m in [re.search(r"_(\d+)_sliderzoom\.jpg$", u)] if m]
        zone = {}
        for z in v.get("zone", []):
            if z.get("n") in nums and z.get("c"):
                zone.setdefault(str(z["c"]), (nums.index(z["n"]), z["b"]))
        if v.get("offerte"):
            log(f"   {v['titolo']}: {len(v['offerte'])} prodotti")
        for o in v.get("offerte", []):
            p = prezzo(o.get("prezzo")) if "€" in (o.get("prezzo") or "") else None
            nome = (o.get("nome") or "").strip()
            if not p or not nome or nome.lower() == "su tutta la linea":
                continue   # offerte "-30% su tutta la linea" senza un prezzo: non si possono mettere in lista
            mecc = o.get("meccanica") or ""
            prima = prezzo(o.get("prima"))
            dettaglio = []
            # 3x2 e simili: il sito dà il totale per N pezzi, nell'app mettiamo il prezzo del singolo pezzo
            m = re.search(r"(\d+)\s*pezzi", o.get("dopo") or "")
            if m and int(m.group(1)) > 1:
                q = int(m.group(1))
                dettaglio.append(f"prendendone {q}: {str(p).replace('.', ',')} € in tutto")
                p = round(p / q, 2)
            if "al pezzo" in (o.get("prezzo") or ""):
                dettaglio.append("prezzo al pezzo")
            unit = o.get("unitario") or ""
            if unit.strip().lower() == "al kg":
                unit = "prezzo al kg"
            sc = re.search(r"-\s?\d+(?:[.,]\d+)?\s?[%€]|\d\s?[xX]\s?\d|\d\+\d\s?gratis", mecc, re.I)
            sconto = sc.group(0).replace(" ", "").replace("X", "x") if sc else ""
            if "gratis" in sconto.lower():
                sconto = sconto.lower().replace("gratis", " gratis")
            note = [v["titolo"]]
            if re.search(r"sottocosto", mecc, re.I):
                pz = re.search(r"([\d.]+)\s*PEZZI", mecc, re.I)
                testo = f"{pz.group(1)} pezzi disponibili" if pz else ""
                if "sottocosto" not in v["titolo"].lower():
                    testo = "Sottocosto" + (", " + testo if testo else "")
                if testo:
                    note.append(testo)
            if re.search(r"su tutta la linea", mecc, re.I):
                note.append("su tutta la linea")
            if re.search(r"spesamica|payback", o.get("carta") or "", re.I):
                note.append("con carta SpesAmica")
            key = (nome.lower(), p, v["id"])
            if key in visti:
                continue
            visti.add(key)
            offerte.append({
                "id": "carrefour-" + uid(o.get("pid"), v["id"]),
                "negozio": n["id"],
                "nome": bel_nome(nome),
                "marca": bel_nome(o.get("marca") or ""),
                "dettaglio": " · ".join(dettaglio),
                "unitario": re.sub(r"€\s?([\d.,]+)", r"\1 €", unit).replace(" Kg", " kg").replace(" Lt", " l"),
                "prezzo": p,
                "prezzo_prima": prima if prima and prima > p else None,
                "sconto": sconto,
                "categoria": categoria(nome),
                "nota": " · ".join(note),
                "immagine": o.get("immagine") or None,
                "link": o.get("link") or v.get("url"),
                "dal": dal,
                "al": al,
            })
            offerte[-1]["vol"] = str(v["id"])
            if str(o.get("codice") or "") in zone:
                pg, box = zone[str(o["codice"])]
                offerte[-1].update(pg=pg, box=box)
    log(f"  Carrefour: {len(dati.get('volantini', []))} volantini, {len(offerte)} offerte con prezzo, "
        f"{sum(1 for o in offerte if 'box' in o)} posizionate sulle pagine")
    return offerte


def carrefour_volantini(ctx, n):
    dati = _carrefour_dati(ctx, n)
    volantini = []
    for v in dati.get("volantini", []):
        dal, al = _date_carrefour(v.get("validita"))
        vv = {"url": v.get("url") or n["volantino"], "nome": v.get("titolo") or "", "dal": dal, "al": al,
              "n": sum(1 for o in v.get("offerte", []) if "€" in (o.get("prezzo") or ""))}
        if v.get("pagine"):
            try:
                vv["pagine"] = salva_pagine(ctx, n["id"], v["id"], v["pagine"], "https://www.carrefour.it/")
            except Exception as e:
                log(f"   pagine Carrefour non scaricate ({vv['nome']}): {e}")
        volantini.append(vv)
    log(f"  Carrefour: {len(volantini)} volantini ({sum(1 for v in volantini if v.get('pagine'))} sfogliabili)")
    return volantini


def conad_volantini(ctx, n):
    v = _CONAD_VOL.get(n["id"])
    if not v:
        raise RuntimeError("nessun volantino Conad letto in questo giro")
    return v


def pulisci_volantini(stati):
    """Cancella le pagine dei volantini che non servono più (scaduti o tolti dal sito)."""
    usate = {str(Path(p).parent) for s in stati for v in s.get("volantini") or [] for p in v.get("pagine") or []}
    if not VOL_DIR.exists():
        return
    for neg in VOL_DIR.iterdir():
        for cart in neg.iterdir() if neg.is_dir() else []:
            if str(cart.relative_to(ROOT)) not in usate:
                shutil.rmtree(cart, ignore_errors=True)
                log(f"  tolte le pagine vecchie {cart.relative_to(ROOT)}")


# ---------------------------------------------------------------- main
FUNZIONI = {"lidl": lidl, "coop": coop, "conad": conad, "carrefour": carrefour}
VOLANTINI = {"lidl": lidl_volantini, "coop": coop_volantini, "carrefour": carrefour_volantini, "conad": conad_volantini}   # link e pagine dei volantini


# ---------- storico prezzi ----------
# data/storico.json: per ogni prodotto (negozio + nome + marca + formato) le coppie [data, prezzo, prezzo_pieno].
# Serve all'app per dire "prezzo più basso degli ultimi mesi". Se qualcosa va storto non blocca nulla.
STORICO = DATA / "storico.json"
STORICO_GIORNI = 400


def _chiave_storico(o):
    t = " ".join(str(o.get(k) or "") for k in ("nome", "marca", "dettaglio")).lower()
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return o["negozio"] + "|" + re.sub(r"[^a-z0-9]+", " ", t).strip()


def aggiorna_storico(offerte, oggi):
    try:
        st = json.loads(STORICO.read_text(encoding="utf-8")) if STORICO.exists() else {}
    except Exception:
        st = {}
    nuovi = 0
    for o in offerte:
        if not isinstance(o.get("prezzo"), (int, float)):
            continue
        k = _chiave_storico(o)
        voce = st.setdefault(k, {"n": o.get("nome", ""), "p": []})
        quando = o.get("dal") or oggi
        riga = [quando, o["prezzo"]] + ([o["prezzo_prima"]] if o.get("prezzo_prima") else [])
        if not any(r[0] == quando and r[1] == o["prezzo"] for r in voce["p"]):
            voce["p"].append(riga)
            voce["p"].sort()
            nuovi += 1
    limite = (datetime.now(timezone.utc) - timedelta(days=STORICO_GIORNI)).date().isoformat()
    for k in list(st):
        st[k]["p"] = [r for r in st[k]["p"] if r[0] >= limite]
        if not st[k]["p"]:
            del st[k]
    STORICO.write_text(json.dumps(st, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"Storico prezzi: {len(st)} prodotti, {nuovi} prezzi nuovi")


class _SoloVolantino(Exception):
    pass


def main():
    precedente = {}
    if OUT.exists():
        try:
            precedente = json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            pass
    vecchie = precedente.get("offerte", [])
    stati_vecchi = {s["id"]: s for s in precedente.get("negozi", [])}
    ora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    solo = set(sys.argv[1:])

    risultato, stati = [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        for n in CFG["negozi"]:
            if n.get("attivo") is False:   # negozio disattivato (es. sito che blocca lo scaricamento): sparisce dall'app
                log(f"== {n['nome']}: disattivato, saltato")
                continue
            if solo and n["id"] not in solo:
                risultato += [o for o in vecchie if o["negozio"] == n["id"]]
                stati.append(stati_vecchi.get(n["id"], {"id": n["id"]}))
                continue
            log(f"== {n['nome']}")
            ctx = browser.new_context(
                user_agent=UA, locale="it-IT", timezone_id="Europe/Rome",
                geolocation={"latitude": 44.6776, "longitude": 11.0410},
                permissions=["geolocation"], viewport={"width": 1366, "height": 900})
            t0 = time.time()
            stato = {"id": n["id"], "nome": n["nome"], "colore": n.get("colore"),
                     "volantino": n.get("volantino"), "negozio": n.get("negozio", "")}
            try:
                if n.get("solo_volantino"):
                    # negozio solo da sfogliare: le offerte non si scaricano (es. Carrefour blocca i server di GitHub).
                    # A ogni giro però si fa una prova leggera: se il blocco è sparito, le offerte tornano da sole.
                    sonda = None
                    try:
                        sonda = _carrefour_dati(ctx, n).get("sonda") if n["tipo"] == "carrefour" else None
                    except Exception as e:
                        log(f"  prova di sblocco non riuscita: {e}")
                    stato["sonda"] = sonda
                    if sonda and sonda.get("stato") == 200 and sonda.get("prodotti"):
                        log(f"  BLOCCO SPARITO ({sonda}): riscarico le offerte")
                        _CARREFOUR.pop(n["id"], None)
                        n = {**n, "solo_volantino": False}
                    else:
                        stato.update(ok=True, n=0, aggiornato=ora, messaggio="", solo_volantino=True)
                        log(f"  solo volantino: offerte non scaricate (prova di sblocco: {sonda})")
                        raise _SoloVolantino()
                off = FUNZIONI[n["tipo"]](ctx, n)
                if len(off) < MIN_OFFERTE:
                    raise RuntimeError(f"trovate solo {len(off)} offerte: il sito potrebbe essere cambiato")
                risultato += off
                stato.update(ok=True, n=len(off), aggiornato=ora, messaggio="")
                log(f"  OK {len(off)} offerte in {time.time() - t0:.0f}s")
            except _SoloVolantino:
                pass
            except Exception as e:
                traceback.print_exc()
                tenute = [o for o in vecchie if o["negozio"] == n["id"]]
                risultato += tenute
                prima = stati_vecchi.get(n["id"], {})
                stato.update(ok=False, n=len(tenute), aggiornato=prima.get("aggiornato"),
                             messaggio=str(e)[:200])
                log(f"  ERRORE: {e} (tengo {len(tenute)} offerte precedenti)")
            if n["tipo"] in VOLANTINI:  # facoltativo: se fallisce restano i link di prima
                try:
                    stato["volantini"] = VOLANTINI[n["tipo"]](ctx, n)
                except Exception as e:
                    log(f"  volantini non trovati: {e}")
                    if stati_vecchi.get(n["id"], {}).get("volantini"):
                        stato["volantini"] = stati_vecchi[n["id"]]["volantini"]
            if _PAGINE_KW.get(n["id"]):
                try:
                    pagine_offerte([o for o in risultato if o["negozio"] == n["id"]], _PAGINE_KW[n["id"]], n["nome"])
                except Exception as e:
                    log(f"  pagine delle offerte non collegate: {e}")
            stati.append(stato)
            ctx.close()
        browser.close()

    pulisci_volantini(stati)
    DATA.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"zona": CFG["zona"], "aggiornato": ora, "negozi": stati,
                               "offerte": risultato}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    log(f"Scritte {len(risultato)} offerte in {OUT}")
    try:
        aggiorna_storico(risultato, ora[:10])
    except Exception as e:
        log(f"  storico prezzi non aggiornato: {e}")
    # esce con errore solo se TUTTE le catene sono fallite (così GitHub ti avvisa)
    if not any(s.get("ok") for s in stati if not solo or s.get("id") in solo):
        sys.exit(1)


if __name__ == "__main__":
    main()
