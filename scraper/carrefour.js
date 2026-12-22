// Gira DENTRO la pagina del negozio su carrefour.it (come farebbe un browser normale).
// Restituisce i volantini del negozio, con offerte (se il volantino ha l'elenco prodotti) e pagine.
async (cfg) => {
  const escludi = new RegExp(cfg.escludi, "i");
  const H = { "X-Requested-With": "XMLHttpRequest" };
  const dom = t => new DOMParser().parseFromString(t, "text/html");
  const testo = e => (e ? e.textContent.replace(/\s+/g, " ").trim() : "");
  const assoluto = u => !u ? "" : u.startsWith("http") ? u : "https://www.carrefour.it" + (u.startsWith("/") ? "" : "/") + u;

  // 1) le schede dei volantini nella pagina del negozio
  // (se le schede arrivano già da fuori, si salta l'elenco: serve quando la pagina aperta è quella delle offerte)
  // prima la pagina già aperta (ha superato il controllo anti-robot); solo se non ha le schede la si riscarica
  const pagina = cfg.schede ? null : document.querySelector(".card a[href]") ? document : dom(await (await fetch(location.pathname)).text());
  const storePath = cfg.storePath || location.pathname.replace(/\/$/, "");
  const schede = cfg.schede ? cfg.schede.slice() : [], visti = new Set();
  for (const a of pagina ? pagina.querySelectorAll(".card a[href]") : []) {
    const m = a.getAttribute("href").match(/\/(\d{4,})$/);
    if (!m || visti.has(m[1])) continue;
    visti.add(m[1]);
    const titolo = testo(a.querySelector(".card__title"));
    if (!titolo || escludi.test(titolo)) continue;
    schede.push({ id: m[1], titolo, validita: testo(a.querySelector(".validity")), url: assoluto(a.getAttribute("href")) });
  }

  // 2) per ogni volantino: pagine da sfogliare + elenco prodotti (solo i volantini principali lo hanno)
  let storeId = cfg.storeId || (pagina.documentElement.innerHTML.match(/storeId=([A-Z0-9]+)/) || [])[1] || "";
  const volantini = [];
  for (const s of schede) {
    const v = { ...s, pagine: [], offerte: [] };
    try {
      const t = await (await fetch(`/on/demandware.store/Sites-carrefour-IT-Site/it_IT/Volantini-Pages?storeId=${storeId}&editionId=${s.id}`, { headers: H })).text();
      const z = [...new Set(t.match(/https?:[^"'\s\\]*_sliderzoom\.jpg/g) || [])];
      const num = u => +((u.match(/_(\d+)_sliderzoom\.jpg$/) || [])[1] || 0);
      v.pagine = z.sort((a, b) => num(a) - num(b));
      // zone cliccabili dei prodotti su ogni pagina: id = codice articolo (lo stesso della foto del prodotto)
      v.zone = [];
      dom(t).querySelectorAll(".flayers-carousel .swiper-zoom-target").forEach((zt, k) => {
        const im = zt.querySelector("img");
        const u = im ? (im.dataset.src || im.getAttribute("src") || "") : "";
        const n = +((u.match(/_(\d+)_slider[a-z]*\.jpg/) || [])[1] || k + 1);
        zt.querySelectorAll(".layer_item").forEach(e => {
          const st = e.getAttribute("style") || "";
          const g = nome => +((st.match(new RegExp(nome + ":\\s*([\\d.]+)%")) || [])[1] || 0);
          v.zone.push({ n, c: e.id.replace(/^a-/, ""), b: [g("left"), g("top"), g("width"), g("height")].map(x => Math.round(x * 10) / 10) });
        });
      });
    } catch (e) { v.errPagine = String(e); }
    if (!cfg.senzaOfferte) try {
      // se la pagina aperta è già quella delle offerte di questo volantino, si legge direttamente
      let l = document, stato = "pagina aperta";
      if (!location.pathname.includes(`/x/${s.id}`)) {
        const r = await fetch(`${storePath}/x/${s.id}?label=all`);
        stato = r.status;
        l = dom(await r.text());
      }
      const fs = l.querySelector('[data-component="flyerSearchComponent"]');
      if (!fs) v.errOfferte = `elenco prodotti assente (${stato}, "${testo(l.querySelector("title")).slice(0, 60)}")`;
      if (fs) {
        const rr = await fetch(fs.dataset.optionAction + "&start=0&sz=2000", { headers: H });
        const tt = await rr.text();
        const g = dom(tt);
        if (!g.querySelector(".flyer-tile")) v.errOfferte = `elenco vuoto (${rr.status}, ${tt.length} caratteri: ${tt.replace(/\s+/g, " ").slice(0, 160)})`;
        for (const tile of g.querySelectorAll(".flyer-tile")) {
          let j = {};
          try { j = JSON.parse(tile.dataset.productJson || "{}"); } catch {}
          const b = tile.querySelector(".discounts-flyer") || tile;
          const img = tile.querySelector("img.tile-image");
          const orig = b.querySelector(".d-prices__original");
          v.offerte.push({
            pid: tile.dataset.pid || j.id || "",
            nome: (j.name || testo(tile.querySelector(".tile-description"))).trim(),
            marca: (j.brand || testo(tile.querySelector(".brand")) || "").trim(),
            immagine: assoluto(img && (img.dataset.src || img.getAttribute("src"))),
            codice: (((img && (img.dataset.src || img.getAttribute("src"))) || "").match(/\/0*(\d+)(?:_\d+)?\.jpg/) || [])[1] || "",
            link: assoluto((tile.querySelector("a.product-link") || {}).getAttribute?.("href")),
            meccanica: testo(b.querySelector(".item-two")),
            carta: testo(b.querySelector(".item-three")),
            prima: orig ? testo(orig.querySelector("span")) : "",
            primaNota: orig ? testo(orig.querySelector(".no-line")) : "",
            prezzo: testo(b.querySelector(".d-prices__final strong")),
            dopo: testo(b.querySelector(".d-prices__after")),
            unitario: testo(b.querySelector(".d-prices__partial")),
          });
        }
      }
    } catch (e) { v.errOfferte = String(e); }
    volantini.push(v);
  }
  // modalità "solo volantino": una sola prova leggera per capire se l'elenco prodotti è di nuovo accessibile
  let sonda = null;
  if (cfg.senzaOfferte && schede.length) {
    try {
      const l = dom(await (await fetch(`${storePath}/x/${schede[0].id}?label=all`)).text());
      const fs = l.querySelector('[data-component="flyerSearchComponent"]');
      if (fs) {
        const r = await fetch(fs.dataset.optionAction + "&start=0&sz=5", { headers: H });
        sonda = { stato: r.status, prodotti: dom(await r.text()).querySelectorAll(".flyer-tile").length };
      } else sonda = { stato: "senza elenco", prodotti: 0 };
    } catch (e) { sonda = { stato: String(e), prodotti: 0 }; }
  }
  return { storeId, volantini, sonda };
}
