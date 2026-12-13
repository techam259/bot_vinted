import argparse
import ctypes
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

BASE_DIR = Path(__file__).resolve().parent


def _parse_args():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--profilo", default=None)
    args, _ = parser.parse_known_args()
    nome = (args.profilo or os.environ.get("VINTED_PROFILE") or "default").strip() or "default"
    return re.sub(r"[^A-Za-z0-9_-]", "_", nome)


def _carica_config_e_profilo(profilo_nome):
    cfg_path = BASE_DIR / "config.json"
    if not cfg_path.exists():
        cfg_path = BASE_DIR / "config.example.json"

    cfg_base = {}
    if cfg_path.exists():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg_base = raw
        except Exception as e:
            raise ValueError(f"Errore di sintassi nella configurazione: {e}")

    profili_cfg_path = BASE_DIR / "profili_config.json"
    cfg_profili = {}
    if profili_cfg_path.exists():
        try:
            raw_p = json.loads(profili_cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw_p, dict):
                cfg_profili = raw_p
        except Exception as e:
            raise ValueError(f"Errore di sintassi in profili_config.json: {e}")

    merged = {**cfg_base}
    if isinstance(cfg_profili.get("default"), dict):
        merged.update(cfg_profili["default"])
    if isinstance(cfg_profili.get(profilo_nome), dict):
        merged.update(cfg_profili[profilo_nome])

    vinted_url = str(merged.get("dominio_vinted") or "https://www.vinted.it").strip().rstrip("/")
    vinted_host = urlparse(vinted_url).netloc or "www.vinted.it"
    armadio = str(merged.get("url_armadio") or "").strip()

    if not armadio or armadio.rstrip("/").endswith("/member") or "TUO_ID" in armadio:
        raise ValueError(
            f"Imposta 'url_armadio' valido per il profilo '{profilo_nome}' (es. {vinted_url}/member/12345678)."
        )

    giorni = max(1, int(merged.get("giorni_attesa_relist", merged.get("giorni", 7))))
    max_relist_ciclo = max(1, int(merged.get("max_relist_per_ciclo", 4)))
    moltiplicatore = float(merged.get("moltiplicatore_prezzo", 1.0))
    arrotonda = bool(merged.get("arrotonda_prezzo", False))
    pacco = str(merged.get("pacco_forzato", merged.get("pacco_predefinito", "Piccola"))).strip() or "Piccola"

    dati_root = BASE_DIR / str(merged.get("cartella_dati") or "dati_locali").strip()
    dir_profilo = dati_root / "profili" / profilo_nome
    dir_profilo.mkdir(parents=True, exist_ok=True)

    browser_tag = (os.environ.get("VINTED_BROWSER") or "edge").strip().lower()
    browser_tag = re.sub(r"[^a-z0-9_-]", "", browser_tag) or "edge"
    profilo_chrome = dir_profilo / f"browser_profile_{browser_tag}"
    profilo_chrome.mkdir(parents=True, exist_ok=True)

    archivio_img = dir_profilo / "archivio_foto"
    archivio_img.mkdir(parents=True, exist_ok=True)

    db_path = dir_profilo / "annunci_db.json"

    return {
        "profilo": profilo_nome,
        "vinted_url": vinted_url,
        "vinted_host": vinted_host,
        "armadio": armadio,
        "giorni": giorni,
        "max_relist_ciclo": max_relist_ciclo,
        "moltiplicatore_prezzo": moltiplicatore,
        "arrotonda_prezzo": arrotonda,
        "pacco_forzato": pacco,
        "dir_profilo": dir_profilo,
        "profilo_chrome": str(profilo_chrome),
        "archivio_img": archivio_img,
        "db_path": db_path,
    }


CFG_ATTIVA = _carica_config_e_profilo(_parse_args())
PROFILO_ATTIVO = CFG_ATTIVA["profilo"]
VINTED_URL = CFG_ATTIVA["vinted_url"]
VINTED_HOST = CFG_ATTIVA["vinted_host"]
ARMADIO = CFG_ATTIVA["armadio"]
GIORNI = CFG_ATTIVA["giorni"]
MAX_RELIST_CICLO = CFG_ATTIVA["max_relist_ciclo"]
MOLTIPLICATORE_PREZZO = CFG_ATTIVA["moltiplicatore_prezzo"]
ARROTONDA_PREZZO = CFG_ATTIVA["arrotonda_prezzo"]
PACCO_FORZATO = CFG_ATTIVA["pacco_forzato"]
PROFILO = CFG_ATTIVA["profilo_chrome"]
ARCHIVIO_IMG = CFG_ATTIVA["archivio_img"]
DB_PATH = CFG_ATTIVA["db_path"]

SEL = {
    "cat": "button[data-testid='category-select-dropdown-input'], button#category, button:has-text('Categoria')",
    "brand": "button[data-testid='brand-select-dropdown-input'], input[data-testid='brand-select-dropdown-input'], button#brand, button:has-text('Brand'), button:has-text('Marca')",
    "size": "button[data-testid='size-select-dropdown-input'], button#size, button:has-text('Taglia')",
    "status": "button[data-testid='status-select-dropdown-input'], button#status, button#condition, button:has-text('Condizioni')",
    "color": "button[data-testid='color-select-dropdown-input'], button#color, button#colors, button:has-text('Colori'), button:has-text('Colore')",
    "package": "button[data-testid*='package'], button[data-testid*='parcel'], button[data-testid*='shipping'], button:has-text('Pacco'), button:has-text('Spedizione')",
}


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)


def pausa(min_s=2.2, max_s=5.2):
    dur = random.uniform(min_s, max_s)
    log(f"Attendo {dur:.1f} secondi...")
    time.sleep(dur)


def _attendi_dom_stabile(page, timeout_ms=7000):
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    except Exception:
        pass
    time.sleep(random.uniform(0.8, 1.6))


def _valuta_js_sicura(page, script, arg=None, tentativi=3):
    ultimo_err = None
    for tent in range(1, tentativi + 1):
        _attendi_dom_stabile(page, timeout_ms=6000)
        try:
            if arg is None:
                return page.evaluate(script)
            return page.evaluate(script, arg)
        except Exception as e:
            ultimo_err = e
            msg = str(e).lower()
            if "execution context was destroyed" in msg or "navigation" in msg or "target closed" in msg:
                time.sleep(random.uniform(1.8, 3.2) * tent)
                continue
            raise
    raise ultimo_err


def _trova_porta_libera(porta_base=9222):
    for p in range(porta_base, porta_base + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return porta_base


def _finestra_sinistra_args():
    if os.name != "nt":
        return ["--window-position=0,0", "--window-size=960,1080"]
    try:
        user32 = ctypes.windll.user32
        screen_w = int(user32.GetSystemMetrics(0))
        screen_h = int(user32.GetSystemMetrics(1))
        if screen_w > 0 and screen_h > 0:
            w = max(600, screen_w // 2)
            h = max(400, screen_h)
            return ["--window-position=0,0", f"--window-size={w},{h}"]
    except Exception:
        pass
    return ["--window-position=0,0", "--window-size=960,1080"]


def _browser_installati():
    trovati = {}

    edge_cands = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for p in edge_cands:
        if p and Path(p).exists():
            trovati["edge"] = str(Path(p).resolve())
            break

    chrome_cands = [
        shutil.which("chrome"),
        shutil.which("chromium"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Chromium\Application\chrome.exe",
    ]
    for p in chrome_cands:
        if p and Path(p).exists():
            trovati["chrome"] = str(Path(p).resolve())
            break

    return trovati


def _scegli_browser_disponibile():
    disponibili = _browser_installati()
    if not disponibili:
        raise RuntimeError("Nessun browser compatibile (Microsoft Edge o Google Chrome) trovato su questo PC.")

    env_b = (os.environ.get("VINTED_BROWSER") or "").strip().lower()
    if env_b in disponibili:
        return env_b, disponibili[env_b]

    if len(disponibili) == 1:
        chiave, _ = next(iter(disponibili.items()))
        nome_b = "Microsoft Edge" if chiave == "edge" else "Google Chrome"
        log(f"Rilevato un solo browser installato sul PC ({nome_b}): avvio automatico.")
        return chiave, disponibili[chiave]

    opzioni = []
    if "edge" in disponibili:
        opzioni.append(("edge", "Microsoft Edge"))
    if "chrome" in disponibili:
        opzioni.append(("chrome", "Google Chrome"))

    sys.stdout.write("\nBrowser installati rilevati su questo PC:\n")
    for idx, (_, etichetta) in enumerate(opzioni, start=1):
        sys.stdout.write(f"  [{idx}] {etichetta}\n")
    sys.stdout.write(f"Scegli browser (1-{len(opzioni)}, INVIO per {opzioni[0][1]}): ")
    sys.stdout.flush()

    try:
        risposta = (sys.stdin.readline() or "").strip().lower()
    except Exception:
        risposta = ""

    if risposta.isdigit():
        scelta_idx = int(risposta) - 1
        if 0 <= scelta_idx < len(opzioni):
            chiave = opzioni[scelta_idx][0]
            return chiave, disponibili[chiave]

    for chiave, etichetta in opzioni:
        if risposta and (risposta == chiave or risposta in etichetta.lower()):
            return chiave, disponibili[chiave]

    chiave_predef = opzioni[0][0]
    return chiave_predef, disponibili[chiave_predef]


def _avvia_chrome_nativo(porta, browser_scelto=None):
    pos_args = _finestra_sinistra_args()
    base_args = [
        f"--remote-debugging-port={porta}",
        f"--user-data-dir={PROFILO}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-blink-features=AutomationControlled",
    ] + pos_args

    disponibili = _browser_installati()
    if not disponibili:
        return False

    ordine = []
    if browser_scelto in disponibili:
        ordine.append(disponibili[browser_scelto])
    for _, exe in disponibili.items():
        if exe not in ordine:
            ordine.append(exe)

    for exe in ordine:
        try:
            subprocess.Popen([exe] + base_args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except Exception:
            continue
    return False


def get_id(url_o_chiave):
    m = re.search(r"/items/(\d+)", str(url_o_chiave or ""))
    if m:
        return m.group(1)
    m2 = re.search(r"(\d+)", str(url_o_chiave or ""))
    return m2.group(1) if m2 else str(url_o_chiave or "").strip()


def carica_db():
    if not DB_PATH.exists():
        log(f"[{PROFILO_ATTIVO}] Database caricato: 0 annunci in memoria.")
        return {}
    try:
        dati = json.loads(DB_PATH.read_text(encoding="utf-8"))
        if not isinstance(dati, dict):
            dati = {}
    except Exception as e:
        log(f"[AVVISO DB] Impossibile leggere annunci_db.json ({e}), riparto da database vuoto.")
        dati = {}
    log(f"[{PROFILO_ATTIVO}] Database caricato: {len(dati)} annunci in memoria.")
    return dati


def salva_db(db):
    DB_PATH.write_text(json.dumps(db, indent=2, ensure_ascii=False), encoding="utf-8")


def _calcola_prezzo_profilo(prezzo_raw):
    txt = str(prezzo_raw or "").replace("\xa0", " ").strip()
    m = re.search(r"(\d+(?:[.,]\d{1,2})?)", txt)
    if not m:
        raise ValueError(f"Prezzo non valido o non rilevato: '{prezzo_raw}'")
    val = float(m.group(1).replace(",", "."))
    nuovo_val = max(1.0, val * MOLTIPLICATORE_PREZZO)
    if ARROTONDA_PREZZO:
        nuovo_val = float(round(nuovo_val))
    return f"{nuovo_val:.2f}".replace(".", ",")





def _pagina_richiede_login(url_str):
    u = (url_str or "").lower()
    return any(
        k in u
        for k in (
            "login",
            "signin",
            "signup",
            "register",
            "oauth",
            "facebook.com",
            "fb.com",
            "checkpoint",
            "auth",
        )
    )


def _pagina_ha_pulsanti_login(page):
    try:
        txt = (page.locator("body").inner_text(timeout=2000) or "").lower()
        return any(
            k in txt
            for k in (
                "accedi con facebook",
                "accedi con google",
                "hai già un account? accedi",
                "hai gia' un account? accedi",
                "registrati o accedi",
            )
        )
    except Exception:
        return False


def vai_a(page, url, tentativi=3):
    log(f"Apro pagina: {url}")
    ultimo_err = None
    for tent in range(1, tentativi + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            _attendi_dom_stabile(page, timeout_ms=7000)
            return
        except Exception as e:
            ultimo_err = e
            err_txt = str(e).lower()
            url_att = (page.url or "").split("?")[0].rstrip("/")
            url_target = (url or "").split("?")[0].rstrip("/")
            if ("err_aborted" in err_txt or "interrupted by another navigation" in err_txt) and url_att == url_target:
                time.sleep(random.uniform(2.0, 3.5))
                _attendi_dom_stabile(page, timeout_ms=6000)
                return
            if tent < tentativi:
                log(f"Navigazione in assestamento (tentativo {tent}/{tentativi}), attendo...")
                time.sleep(random.uniform(2.5, 4.5) * tent)
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=8000)
                except Exception:
                    pass
            else:
                raise ultimo_err


def _gestisci_errore_sistema_vinted(page):
    try:
        txt = (page.locator("body").inner_text(timeout=1800) or "").lower()
    except Exception:
        return
    if "qualcosa è andato storto" in txt or "something went wrong" in txt:
        btn = page.locator("button:has-text('Riprova'):visible, button:has-text('Retry'):visible").first
        try:
            if btn.is_visible(timeout=1200):
                btn.click(force=True)
                pausa(2.5, 4.0)
        except Exception:
            pass


def _parsa_eta_testo(testo):
    oggi = datetime.now()
    t = re.sub(r"\s+", " ", (testo or "").lower()).strip()
    if not t:
        return None

    m_iso = re.search(r"\b(20\d{2}-\d{2}-\d{2}(?:[t ]\d{2}:\d{2}:\d{2})?)\b", t)
    if m_iso:
        try:
            dt = datetime.fromisoformat(m_iso.group(1).replace(" ", "T"))
            if dt <= oggi + timedelta(days=1):
                return dt.isoformat()
        except Exception:
            pass

    if re.search(r"\b(oggi|adesso|pochi secondi fa|pochi istanti fa|just now|today)\b", t):
        return oggi.isoformat()

    if re.search(r"\b(ieri|yesterday)\b", t):
        return (oggi - timedelta(days=1)).isoformat()

    m_min = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(\d+)\s*(?:minut[oi]|min|minutes?)\s+fa\b", t)
    if m_min:
        return (oggi - timedelta(minutes=int(m_min.group(1)))).isoformat()

    m_ore = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(?:un'|una\s+)?(\d+)?\s*(?:or[ae]|hour[s]?)\s+fa\b", t)
    if m_ore:
        ore = int(m_ore.group(1)) if m_ore.group(1) else 1
        return (oggi - timedelta(hours=ore)).isoformat()

    m_gg = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(\d+)\s*(?:giorn[oi]|day[s]?)\s+fa\b", t)
    if m_gg:
        return (oggi - timedelta(days=int(m_gg.group(1)))).isoformat()

    m_sett = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(?:una?\s+)?(\d+)?\s*(?:settiman[ae]|week[s]?)\s+fa\b", t)
    if m_sett:
        sett = int(m_sett.group(1)) if m_sett.group(1) else 1
        return (oggi - timedelta(weeks=sett)).isoformat()

    m_mesi = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(?:un\s+|un'|uno\s+)?(\d+)?\s*(?:mes[ei]|month[s]?)\s+fa\b", t)
    if m_mesi:
        mesi = int(m_mesi.group(1)) if m_mesi.group(1) else 1
        return (oggi - timedelta(days=mesi * 30)).isoformat()

    m_anni = re.search(r"\b(?:caricato\s+|aggiornato\s+)?(?:un\s+|un'|uno\s+)?(\d+)?\s*(?:ann[oi]|year[s]?)\s+fa\b", t)
    if m_anni:
        anni = int(m_anni.group(1)) if m_anni.group(1) else 1
        return (oggi - timedelta(days=anni * 365)).isoformat()

    return None


def estrai_data_reale(page):
    try:
        dt_attrs = _valuta_js_sicura(
            page,
            """() => {
                const out = [];
                for (const el of document.querySelectorAll("time[datetime], [data-testid*='upload'], [data-testid*='time'], [data-testid*='date'], meta[property*='published'], meta[name*='date']")) {
                    const dt = el.getAttribute("datetime") || el.getAttribute("content") || "";
                    const txt = (el.innerText || el.textContent || "").trim();
                    if (dt) out.push(dt);
                    if (txt) out.push(txt);
                }
                return out.slice(0, 30);
            }""",
        )
        for cand in dt_attrs or []:
            parsed = _parsa_eta_testo(cand)
            if parsed:
                return parsed
    except Exception:
        pass

    try:
        testo = page.locator("body").inner_text(timeout=3500) or ""
        for riga in testo.splitlines():
            low = riga.lower()
            if any(k in low for k in ("caricato", "aggiornato", "fa", "oggi", "ieri", "minuti", "ore", "giorn", "settiman", "mes", "ann")):
                parsed = _parsa_eta_testo(riga)
                if parsed:
                    return parsed
        return _parsa_eta_testo(testo)
    except Exception:
        return None


def _raccogli_url_foto_da_pagina(page):
    _attendi_dom_stabile(page, timeout_ms=7000)
    try:
        _valuta_js_sicura(
            page,
            """() => {
                window.scrollBy({ top: Math.floor(window.innerHeight * 0.45), behavior: "instant" });
            }""",
        )
        time.sleep(random.uniform(0.7, 1.2))
        _valuta_js_sicura(page, "() => { window.scrollTo({ top: 0, behavior: 'instant' }); }")
        time.sleep(random.uniform(0.5, 0.9))
    except Exception:
        pass

    return (
        _valuta_js_sicura(
            page,
            """() => {
                const urls = [];
                const escluse = [
                    "avatar", "icon", "logo", "badge", "sprite", "placeholder",
                    "banner", "promo", "user", "member", "seller", "profile", "favicon"
                ];
                const areeEscluse = "header, footer, nav, aside, [data-testid*='similar'], [data-testid*='recommend'], [data-testid*='seller'], [data-testid*='user'], [class*='carousel']";
                const contenitori = [
                    "[data-testid*='item-photo'] img",
                    "[data-testid*='item-photos'] img",
                    "[data-testid*='photo'] img",
                    "[class*='item-photo'] img",
                    "[class*='item-photos'] img",
                    "picture img",
                    "main img"
                ];

                const aggiungiUrl = (raw) => {
                    if (!raw || typeof raw !== "string") return;
                    const pulito = raw.trim();
                    if (!pulito.startsWith("http")) return;
                    if (pulito.startsWith("data:") || pulito.startsWith("blob:")) return;
                    const low = pulito.toLowerCase();
                    if (escluse.some(p => low.includes(p))) return;
                    if (!urls.includes(pulito)) urls.push(pulito);
                };

                for (const sel of contenitori) {
                    for (const img of document.querySelectorAll(sel)) {
                        if (img.closest(areeEscluse)) continue;
                        const style = window.getComputedStyle(img);
                        if (style.display === "none" || style.visibility === "hidden") continue;
                        const w = img.naturalWidth || img.width || 0;
                        const h = img.naturalHeight || img.height || 0;
                        if (w > 0 && h > 0 && Math.max(w, h) < 120) continue;

                        aggiungiUrl(img.currentSrc);
                        aggiungiUrl(img.getAttribute("src"));
                        aggiungiUrl(img.getAttribute("data-src"));

                        const srcset = img.getAttribute("srcset") || img.getAttribute("data-srcset") || "";
                        if (srcset) {
                            const parti = srcset.split(",").map(x => x.trim().split(" ")[0]).filter(Boolean);
                            if (parti.length) aggiungiUrl(parti[parti.length - 1]);
                        }
                    }
                }
                return urls;
            }""",
        )
        or []
    )


def _scarica_immagini_articolo(page, item_id, img_urls):
    import base64

    cartella = ARCHIVIO_IMG / str(item_id)
    cartella.mkdir(parents=True, exist_ok=True)

    esistenti = sorted(
        p
        for p in cartella.iterdir()
        if p.is_file()
        and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
        and p.stat().st_size > 1024
    )
    if esistenti:
        log(f"Foto gia' presenti in locale per ID {item_id} ({len(esistenti)} file).")
        return [str(p.resolve()) for p in esistenti]

    salvate = []
    headers_req = {"Referer": page.url or f"{VINTED_URL}/"}
    for idx, img_u in enumerate((img_urls or [])[:12], start=1):
        if not img_u:
            continue
        data = None

        # 1. Tentativo tramite fetch diretto nel contesto browser (mantiene cookie e sessione CDN)
        try:
            b64_data = _valuta_js_sicura(
                page,
                """async (u) => {
                    try {
                        const r = await fetch(u, { credentials: "include" });
                        if (!r.ok) return null;
                        const buf = await r.arrayBuffer();
                        if (!buf || buf.byteLength <= 1024) return null;
                        const bytes = new Uint8Array(buf);
                        let bin = "";
                        const chunk = 0x8000;
                        for (let i = 0; i < bytes.length; i += chunk) {
                            bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                        }
                        return btoa(bin);
                    } catch (_) {
                        return null;
                    }
                }""",
                img_u,
            )
            if b64_data:
                corrente = base64.b64decode(b64_data)
                if corrente and len(corrente) > 1024:
                    data = corrente
        except Exception:
            pass

        # 2. Tentativo tramite fetch anonimo (senza credentials, utile su CDN con CORS aperto)
        if not data:
            try:
                b64_anon = _valuta_js_sicura(
                    page,
                    """async (u) => {
                        try {
                            const r = await fetch(u);
                            if (!r.ok) return null;
                            const buf = await r.arrayBuffer();
                            if (!buf || buf.byteLength <= 1024) return null;
                            const bytes = new Uint8Array(buf);
                            let bin = "";
                            const chunk = 0x8000;
                            for (let i = 0; i < bytes.length; i += chunk) {
                                bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
                            }
                            return btoa(bin);
                        } catch (_) {
                            return null;
                        }
                    }""",
                    img_u,
                )
                if b64_anon:
                    corrente = base64.b64decode(b64_anon)
                    if corrente and len(corrente) > 1024:
                        data = corrente
            except Exception:
                pass

        # 3. Fallback tramite Playwright request API
        if not data:
            for client in (getattr(page.context, "request", None), getattr(page, "request", None)):
                if client is None:
                    continue
                try:
                    resp = client.get(img_u, headers=headers_req, timeout=20000)
                    if resp.ok:
                        corrente = resp.body()
                        if corrente and len(corrente) > 1024:
                            data = corrente
                            break
                except Exception:
                    continue

        if data:
            dest = cartella / f"foto_{idx:02d}.jpg"
            dest.write_bytes(data)
            salvate.append(str(dest.resolve()))
            time.sleep(random.uniform(0.3, 0.7))
        else:
            log(f"[AVVISO FOTO] Download foto {idx} fallito per ID {item_id}.")

    log(f"Scaricate {len(salvate)} foto in locale per ID {item_id}.")
    return salvate


def estrai_dati_base(page, url, leggi_edit=True):
    item_id = get_id(url)
    log(f"Leggo i dati dell'annuncio: {url}")
    vai_a(page, url)
    pausa(2.6, 4.5)
    _gestisci_errore_sistema_vinted(page)

    if _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
        raise RuntimeError(
            f"Avviso login: reindirizzato alla pagina di login durante la lettura di ID {item_id} ({url}) -> URL attuale: {page.url}"
        )

    try:
        testo_pagina = (page.locator("body").inner_text(timeout=3500) or "").lower()
    except Exception:
        testo_pagina = ""

    if any(
        k in testo_pagina
        for k in (
            "questa pagina non esiste",
            "questo articolo è stato eliminato",
            "questo articolo non è più disponibile",
            "articolo venduto",
        )
    ):
        return {"venduto": True, "item_id": item_id, "immagini": []}

    info_dom = (
        _valuta_js_sicura(
            page,
            """() => {
                const bodyTxt = (document.body.innerText || "");
                let titolo = "";
                const h1 = document.querySelector("h1[data-testid='item-title'], [data-testid='item-title'], h1");
                if (h1) titolo = (h1.innerText || "").trim();
                if (!titolo) {
                    const ogTitle = document.querySelector("meta[property='og:title']");
                    if (ogTitle) titolo = (ogTitle.getAttribute("content") || "").split("|")[0].split("-")[0].trim();
                }

                let descrizione = "";
                const descEl = document.querySelector("[data-testid='item-description'], [itemprop='description']");
                if (descEl) descrizione = (descEl.innerText || "").trim();

                let prezzo = "";
                const priceEl = document.querySelector("[data-testid='item-price'], [itemprop='price'], .item-price");
                if (priceEl) {
                    const rawP = (priceEl.getAttribute("content") || priceEl.innerText || "").replace(/\\u00a0/g, " ").trim();
                    const mP = rawP.match(/(\\d+(?:[.,]\\d{1,2})?)/);
                    if (mP) prezzo = mP[1].replace(".", ",");
                }
                if (!prezzo) {
                    const mBodyP = bodyTxt.match(/(\\d+[.,]\\d{2})\\s*€/);
                    if (mBodyP) prezzo = mBodyP[1].replace(".", ",");
                }

                const categorie = [];
                const ignoreCrumb = new Set(["home", "catalogo", "tutti", "all", "vinted"]);
                for (const a of document.querySelectorAll("nav a, [aria-label*='breadcrumb'] a, [data-testid*='breadcrumb'] a")) {
                    const t = (a.innerText || "").trim();
                    if (t && !ignoreCrumb.has(t.toLowerCase()) && !categorie.includes(t)) {
                        categorie.push(t);
                    }
                }

                const dettagli = {};
                const righe = bodyTxt.split("\\n").map(r => r.trim()).filter(Boolean);
                for (let i = 0; i < righe.length - 1; i++) {
                    const k = righe[i].toLowerCase();
                    const v = righe[i + 1];
                    if (!v || v.length > 60) continue;
                    if ((k === "brand" || k === "marca") && !dettagli.brand) dettagli.brand = v;
                    if ((k === "taglia" || k === "size") && !dettagli.size) dettagli.size = v;
                    if ((k === "condizioni" || k === "stato") && !dettagli.status) dettagli.status = v;
                    if ((k === "colore" || k === "colori") && !dettagli.color) dettagli.color = v;
                }

                return { titolo, descrizione, prezzo, categorie, dettagli };
            }""",
        )
        or {}
    )

    frasi_ui_vietate = ("verifica le informazioni", "modifica annuncio", "vinted", "accedi", "registrati")
    titolo = (info_dom.get("titolo") or "").strip()
    if any(w in titolo.lower() for w in frasi_ui_vietate):
        titolo = ""

    prezzo = (info_dom.get("prezzo") or "").strip()
    descrizione = (info_dom.get("descrizione") or "").strip()
    categorie = info_dom.get("categorie") or []
    dettagli = info_dom.get("dettagli") or {}

    data_reale = estrai_data_reale(page)
    if not data_reale:
        raise RuntimeError(f"Avviso data: data di caricamento reale non trovata per ID {item_id}; salto l'articolo.")

    img_urls = _raccogli_url_foto_da_pagina(page)
    dati_essenziali_completi = bool(titolo and len(titolo) >= 2 and prezzo and img_urls)

    if leggi_edit and not dati_essenziali_completi:
        try:
            edit_url = f"{VINTED_URL}/items/{item_id}/edit"
            vai_a(page, edit_url)
            if _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
                log(f"[INFO EDIT] /edit ha richiesto login per ID {item_id}; mantengo i dati letti sulla pagina pubblica.")
            else:
                pausa(2.4, 4.0)
                edit_info = (
                    _valuta_js_sicura(
                        page,
                        """() => {
                            const tEl = document.querySelector("input[name='title'], #title");
                            const dEl = document.querySelector("textarea[name='description'], #description");
                            const pEl = document.querySelector("input[name='price'], #price");
                            const cEl = document.querySelector("button[data-testid='category-select-dropdown-input'], button#category");
                            const bEl = document.querySelector("button[data-testid='brand-select-dropdown-input'], input[data-testid='brand-select-dropdown-input'], button#brand");
                            const sEl = document.querySelector("button[data-testid='size-select-dropdown-input'], button#size");

                            const txtClean = (el) => {
                                if (!el) return "";
                                const v = (el.value || el.innerText || "").trim();
                                if (!v || v.toLowerCase().includes("seleziona")) return "";
                                const lines = v.split("\\n").map(x => x.trim()).filter(Boolean);
                                return lines.length > 1 ? lines[lines.length - 1] : lines[0];
                            };

                            return {
                                titolo: tEl ? (tEl.value || "").trim() : "",
                                descrizione: dEl ? (dEl.value || "").trim() : "",
                                prezzo: pEl ? (pEl.value || "").trim().replace(".", ",") : "",
                                categoria: txtClean(cEl),
                                brand: txtClean(bEl),
                                taglia: txtClean(sEl),
                            };
                        }""",
                    )
                    or {}
                )
                if edit_info.get("titolo") and not titolo and not any(w in edit_info["titolo"].lower() for w in frasi_ui_vietate):
                    titolo = edit_info["titolo"]
                if edit_info.get("descrizione") and not descrizione:
                    descrizione = edit_info["descrizione"]
                if edit_info.get("prezzo") and not prezzo:
                    prezzo = edit_info["prezzo"]
                if edit_info.get("categoria") and edit_info["categoria"].lower() != "categoria":
                    categorie = [c.strip() for c in re.split(r"[›>/]", edit_info["categoria"]) if c.strip()]
                if edit_info.get("brand") and edit_info["brand"].lower() != "brand":
                    dettagli["brand"] = edit_info["brand"]
                if edit_info.get("taglia") and edit_info["taglia"].lower() != "taglia":
                    dettagli["size"] = edit_info["taglia"]

                if not img_urls:
                    img_urls = _raccogli_url_foto_da_pagina(page)
        except Exception as e:
            if not (titolo and len(titolo) >= 2 and prezzo and img_urls):
                raise RuntimeError(f"Avviso edit: impossibile leggere pagina modifica per ID {item_id} ({e}); salto l'articolo.")
            log(f"[INFO EDIT] /edit non accessibile per ID {item_id} ({e}), proseguo con dati pubblici.")

    if not titolo or len(titolo) < 2:
        raise RuntimeError(f"Avviso titolo: titolo reale non rilevabile per l'annuncio ID {item_id}; salto l'articolo.")

    if not prezzo:
        raise RuntimeError(f"Avviso prezzo: prezzo reale non rilevabile per l'annuncio ID {item_id}; salto l'articolo.")

    log(f"Titolo letto: '{titolo}'")
    log(f"Prezzo letto: {prezzo} euro")
    log(f"Data caricamento reale rilevata: {data_reale}")

    immagini = _scarica_immagini_articolo(page, item_id, img_urls)
    if not immagini:
        raise RuntimeError(f"Avviso foto: nessuna foto valida scaricata per ID {item_id}; salto l'articolo.")

    return {
        "venduto": False,
        "item_id": item_id,
        "titolo": titolo,
        "descrizione": descrizione,
        "prezzo": prezzo,
        "prezzo_calcolato": _calcola_prezzo_profilo(prezzo),
        "categorie": categorie,
        "dettagli": dettagli,
        "data_inserimento": data_reale,
        "immagini": immagini,
        "url": url,
    }


def elimina_annuncio(page, url):
    item_id = get_id(url)
    log(f"Elimino il vecchio annuncio ID {item_id} ({url})...")
    vai_a(page, url)
    pausa(2.4, 4.0)

    if _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
        raise RuntimeError(f"Avviso login: reindirizzato alla pagina di login prima di eliminare ID {item_id} ({page.url}).")

    btn_cancella = page.locator(
        "button:has-text('Cancella'):visible, button:has-text('Elimina'):visible, [data-testid='item-delete-button']:visible"
    ).first
    if not btn_cancella.is_visible(timeout=2000):
        raise RuntimeError(f"Avviso eliminazione: pulsante Cancella/Elimina non trovato per ID {item_id}.")

    btn_cancella.scroll_into_view_if_needed(timeout=2000)
    time.sleep(random.uniform(0.3, 0.7))
    btn_cancella.click(force=True)
    pausa(1.8, 3.0)

    btn_conferma = page.locator(
        "[role='dialog'] button:has-text('Cancella'):visible, [role='dialog'] button:has-text('Elimina'):visible, [role='dialog'] button:has-text('Conferma'):visible, [data-testid='item-delete-confirm-button']:visible"
    ).first
    if not btn_conferma.is_visible(timeout=2500):
        raise RuntimeError(f"Avviso eliminazione: conferma cancellazione non trovata per ID {item_id}.")

    btn_conferma.click(force=True)
    pausa(3.0, 4.8)
    log(f"Vecchio annuncio ID {item_id} cancellato con successo.")





def check_login(ctx):
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    profile_url = ARMADIO.strip() if ARMADIO else f"{VINTED_URL}/"
    log(f"Verifico se la sessione Vinted e' gia' attiva sul profilo ({profile_url})...")
    vai_a(page, profile_url)
    pausa(2.5, 4.0)

    pagine_aperte = list(ctx.pages)
    serve_login = (
        _pagina_richiede_login(page.url)
        or any(_pagina_richiede_login(p.url) for p in pagine_aperte)
        or _pagina_ha_pulsanti_login(page)
    )

    if serve_login:
        log("PAUSA LOGIN: completa l'accesso su Vinted (anche tramite Facebook) nella finestra del browser.")
        log("Non c'e' alcun limite di tempo: procedero' solo quando premi INVIO.")
        sys.stdout.flush()
        input("\n>>> PAUSA LOGIN: quando hai completato l'accesso sul profilo Vinted, premi INVIO qui... ")
        pausa(2.5, 4.0)

        for p_cand in reversed(list(ctx.pages)):
            try:
                u_c = (p_cand.url or "").lower()
                if VINTED_HOST.lower() in u_c and not _pagina_richiede_login(u_c):
                    page = p_cand
                    break
            except Exception:
                continue

        vai_a(page, profile_url)
        pausa(2.5, 4.0)

        while _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
            log("Risulta ancora una schermata di accesso: completa il login nel browser.")
            sys.stdout.flush()
            input("\n>>> PAUSA LOGIN: premi INVIO solo quando vedi il profilo Vinted loggato... ")
            pausa(2.5, 4.0)
            vai_a(page, profile_url)
            pausa(2.5, 4.0)

    log("Sessione attiva confermata.")
    return page


def raccogli_tutti_annunci(page, wardrobe_url=None):
    target_wardrobe = (wardrobe_url or ARMADIO).strip()
    log(f"Vado al tuo armadio Vinted ({target_wardrobe}) e scorro fino in fondo...")
    vai_a(page, target_wardrobe)
    pausa(2.8, 4.6)

    if _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
        raise RuntimeError(f"Avviso login: sessione non attiva durante la scansione dell'armadio ({page.url}).")

    raccolti = []
    visti = set()
    stagnanti = 0

    while True:
        hrefs = (
            _valuta_js_sicura(
                page,
                """(baseUrl) => {
                    const out = [];
                    const cleanBase = (baseUrl || "https://www.vinted.it").replace(/\\/+$/, "");
                    for (const a of document.querySelectorAll("a[href*='/items/']")) {
                        const href = a.getAttribute("href") || "";
                        const m = href.match(/\\/items\\/(\\d+)/);
                        if (!m) continue;
                        const cardTxt = ((a.closest("[data-testid*='item'], article, div") || a).innerText || "").toLowerCase();
                        if (cardTxt.includes("venduto") || cardTxt.includes("sold")) continue;
                        const full = href.startsWith("http") ? href.split("?")[0] : (cleanBase + "/items/" + m[1]);
                        out.push(full);
                    }
                    return out;
                }""",
                VINTED_URL,
            )
            or []
        )

        nuovi = 0
        for u in hrefs:
            if u not in visti:
                visti.add(u)
                raccolti.append(u)
                nuovi += 1

        log(f"Annunci disponibili raccolti finora (esclusi venduti): {len(raccolti)}")
        if nuovi == 0:
            stagnanti += 1
        else:
            stagnanti = 0

        if stagnanti >= 5:
            break

        clicco_altro = False
        for sel_btn in [
            "button:has-text('Mostra altri'):visible",
            "button:has-text('Carica altri'):visible",
            "button:has-text('Vedi altri'):visible",
            "button:has-text('Show more'):visible",
            "button:has-text('Load more'):visible",
        ]:
            try:
                btn = page.locator(sel_btn).first
                if btn.is_visible(timeout=500):
                    _clicca_elemento(page, btn)
                    clicco_altro = True
                    break
            except Exception:
                continue

        step_ratio = random.uniform(0.75, 0.95)
        _valuta_js_sicura(
            page,
            """(ratio) => {
                const step = Math.max(450, Math.floor(window.innerHeight * ratio));
                window.scrollBy({ top: step, behavior: "smooth" });
                for (const el of document.querySelectorAll("div, main, section")) {
                    const style = window.getComputedStyle(el);
                    if ((style.overflowY === "auto" || style.overflowY === "scroll") && el.scrollHeight > el.clientHeight + 200) {
                        el.scrollTop = Math.min(el.scrollHeight, el.scrollTop + step);
                    }
                }
            }""",
            step_ratio,
        )
        pausa(2.8, 4.2 if clicco_altro else 5.0)

    return raccolti


def pulisci_articoli_venduti(db, links):
    ids_attivi = {get_id(u) for u in links if get_id(u)}
    chiavi_da_rimuovere = []
    for k in list(db.keys()):
        kid = get_id(k)
        if kid and kid not in ids_attivi:
            chiavi_da_rimuovere.append(k)
            cartella = ARCHIVIO_IMG / kid
            if cartella.exists():
                shutil.rmtree(cartella, ignore_errors=True)
                log(f"[PULIZIA VENDUTO] Cancellate foto locali per ID {kid}.")
    for k in chiavi_da_rimuovere:
        del db[k]
    if chiavi_da_rimuovere:
        salva_db(db)


def estrai_taglia_da_testo(titolo, descrizione):
    testo = f"{titolo or ''} {descrizione or ''}"
    m = re.search(
        r"\b(?:tg\.?|taglia|size|nr\.?|numero)\s*[:\-]?\s*(XXS|XS|S|M|L|XL|XXL|2XL|3XL|4XL|\d{2,3}(?:\s*/\s*\d{2,3})?)\b",
        testo,
        re.IGNORECASE,
    )
    if m:
        return re.sub(r"\s+", "", m.group(1)).upper()
    m2 = re.search(r"\b(XXS|XS|XXL|2XL|3XL|4XL)\b", testo, re.IGNORECASE)
    if m2:
        return m2.group(1).upper()
    m3 = re.search(r"\b(\d{2})\b", testo)
    return m3.group(1) if m3 else ""


def _ottieni_taglia_articolo(dati, titolo_pulito):
    det = dati.get("dettagli") or {}
    raw = (det.get("size") or det.get("taglia") or "").strip()
    if raw:
        m_num = re.search(r"\b(\d{2,3})\b", raw)
        if m_num:
            return m_num.group(1)
        return raw
    return estrai_taglia_da_testo(titolo_pulito, dati.get("descrizione"))


def prepara_immagini_per_upload(percorsi_foto, max_lato=1600, qualita=85):
    try:
        from PIL import Image, ImageOps
    except Exception:
        return [str(Path(p).resolve()) for p in (percorsi_foto or []) if Path(p).exists()]

    pronte = []
    for p_str in percorsi_foto or []:
        src = Path(p_str)
        if not src.exists():
            continue

        out_dir = src.parent / "_upload_ready"
        out_dir.mkdir(parents=True, exist_ok=True)
        dst = out_dir / f"{src.stem}.jpg"

        try:
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "P"):
                    sfondo = Image.new("RGB", im.size, (255, 255, 255))
                    if im.mode == "P":
                        im = im.convert("RGBA")
                    mask = im.split()[-1] if "A" in im.getbands() else None
                    sfondo.paste(im, mask=mask)
                    im = sfondo
                elif im.mode != "RGB":
                    im = im.convert("RGB")

                larghezza, altezza = im.size
                lato_max = max(larghezza, altezza)
                if lato_max > max_lato:
                    rapporto = max_lato / float(lato_max)
                    nuova_dim = (max(1, int(larghezza * rapporto)), max(1, int(altezza * rapporto)))
                    im = im.resize(nuova_dim, Image.Resampling.LANCZOS)

                im.save(dst, format="JPEG", quality=qualita, optimize=True)
                pronte.append(str(dst.resolve()))
        except Exception as e:
            log(f"[AVVISO FOTO] Impossibile risalvare '{src.name}' ({e}), uso l'originale.")
            pronte.append(str(src.resolve()))

    return pronte


def _clicca_elemento(page, el):
    try:
        el.scroll_into_view_if_needed(timeout=3000)
        time.sleep(0.2)
        box = el.bounding_box(timeout=2000)
        if box and box["width"] > 0 and box["height"] > 0:
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            return
    except Exception:
        pass

    try:
        el.click(force=True, timeout=3000)
        return
    except Exception:
        pass

    el.evaluate("node => { if (node && typeof node.click === 'function') node.click(); }")


def _campo_visibile(page, sel_in, etichetta):
    selettori = (
        f"{sel_in}, "
        f"button:has-text('{etichetta}'):visible, "
        f"input[placeholder*='{etichetta}']:visible, "
        f"[aria-label*='{etichetta}']:visible"
    )
    el = page.locator(selettori).first
    try:
        return el.is_visible(timeout=1500)
    except Exception:
        return False


def _leggi_testo_campo(page, sel_in, etichetta):
    selettori = (
        f"{sel_in}, "
        f"button:has-text('{etichetta}'):visible, "
        f"input[placeholder*='{etichetta}']:visible, "
        f"[aria-label*='{etichetta}']:visible"
    )
    el = page.locator(selettori).first
    try:
        if not el.is_visible(timeout=1500):
            return ""
    except Exception:
        return ""
    try:
        val = (el.input_value(timeout=1500) or "").strip()
        if val and "seleziona" not in val.lower() and etichetta.lower() != val.lower().strip():
            return val
    except Exception:
        pass
    try:
        txt = (el.inner_text(timeout=1500) or "").strip()
        if txt and "seleziona" not in txt.lower() and etichetta.lower() != txt.lower().strip():
            righe = [r.strip() for r in txt.split("\n") if r.strip()]
            if len(righe) >= 2 and righe[0].lower() == etichetta.lower():
                return righe[-1]
            return txt
    except Exception:
        pass
    return ""


def _chiudi_menu_aperto(page):
    btn_chiudi = page.locator(
        "[role='dialog'] button:has-text('Fatto'):visible, "
        "[role='dialog'] button:has-text('Salva'):visible, "
        "[role='dialog'] button:has-text('Conferma'):visible"
    ).first
    try:
        if btn_chiudi.is_visible(timeout=800):
            _clicca_elemento(page, btn_chiudi)
            pausa(0.6, 1.0)
            return
    except Exception:
        pass
    try:
        if (
            page.locator(
                "[data-radix-popper-content-wrapper]:visible, [role='dialog']:visible, [role='menu']:visible, [role='listbox']:visible"
            )
            .first.is_visible(timeout=500)
        ):
            page.keyboard.press("Escape")
            pausa(0.5, 0.9)
    except Exception:
        pass


def seleziona_pacco_piccolo(page):
    log(f"Imposto dimensione pacco / spedizione su '{PACCO_FORZATO}'...")

    selettori_trigger = [
        SEL.get("package", ""),
        "[data-testid*='package']",
        "[data-testid*='parcel']",
        "[data-testid*='shipping']",
        "button:has-text('Dimensione pacco'):visible",
        "button:has-text('Pacco'):visible",
        "button:has-text('Spedizione'):visible",
        "[aria-label*='pacco']:visible",
        "[aria-label*='Pacco']:visible",
        "[aria-label*='spedizione']:visible",
    ]
    for s in selettori_trigger:
        if not s:
            continue
        try:
            trig = page.locator(s).first
            if trig.is_visible(timeout=900):
                _clicca_elemento(page, trig)
                pausa(1.0, 1.8)
                break
        except Exception:
            continue

    target_pacco = (PACCO_FORZATO or "Piccola").strip()
    candidati_sel = [
        f"label:has-text('{target_pacco}'):visible",
        f"[role='radio']:has-text('{target_pacco}'):visible",
        f"[role='menuitemradio']:has-text('{target_pacco}'):visible",
        f"[role='menuitem']:has-text('{target_pacco}'):visible",
        f"[role='option']:has-text('{target_pacco}'):visible",
        f"button:has-text('{target_pacco}'):visible",
        f"[role='button']:has-text('{target_pacco}'):visible",
        f".web_ui__Cell__cell:has-text('{target_pacco}'):visible",
    ]

    for s in candidati_sel:
        try:
            locs = page.locator(s).all()
        except Exception:
            locs = []
        for el in locs:
            try:
                if not el.is_visible(timeout=600):
                    continue
                txt = (el.inner_text(timeout=800) or "").strip()
                righe = [r.strip() for r in txt.split("\n") if r.strip()]
                prima = righe[0].lower() if righe else ""
                p_low = target_pacco.lower()
                if prima == p_low or prima.startswith(p_low + " ") or p_low in prima:
                    _clicca_elemento(page, el)
                    _chiudi_menu_aperto(page)
                    log(f"Dimensione pacco / spedizione impostata su '{target_pacco}'.")
                    pausa(1.0, 1.6)
                    return True
            except Exception:
                continue

    _chiudi_menu_aperto(page)
    log(f"Sezione o opzione '{target_pacco}' per il pacco non presente o non visibile: salto.")
    return False


def seleziona_colore(page, colore_val=None):
    log("Controllo/imposto Colori sul valore consigliato...")

    selettori_colore = (
        f"{SEL['color']}, "
        "button:has-text('Colore'):visible, "
        "button:has-text('Colori'):visible, "
        "input[placeholder*='Colore']:visible, "
        "input[placeholder*='Colori']:visible, "
        "[aria-label*='Colore']:visible, "
        "[aria-label*='Colori']:visible"
    )
    campo = page.locator(selettori_colore).first
    try:
        if not campo.is_visible(timeout=2000):
            log("Campo Colori non visibile per questa categoria: salto.")
            return
    except Exception:
        log("Campo Colori non visibile per questa categoria: salto.")
        return

    valore_gia_presente = _leggi_testo_campo(page, SEL["color"], "Colori") or _leggi_testo_campo(page, SEL["color"], "Colore")
    if valore_gia_presente and valore_gia_presente.lower() not in {"colore", "colori", "seleziona"}:
        log(f"Colori gia' impostato/suggerito su '{valore_gia_presente}': mantengo selezione.")
        return

    _clicca_elemento(page, campo)
    pausa(1.5, 2.5)

    voci_sel = (
        "[data-radix-popper-content-wrapper] [role='menuitem'], "
        "[data-radix-popper-content-wrapper] [role='option'], "
        "[data-radix-popper-content-wrapper] [role='button'], "
        "[data-radix-popper-content-wrapper] li, "
        "[data-radix-popper-content-wrapper] .web_ui__Cell__cell, "
        "[data-radix-popper-content-wrapper] label, "
        "[role='dialog'] [role='button'], "
        "[role='dialog'] .web_ui__Cell__cell, "
        "[role='dialog'] li, "
        "[role='dialog'] label, "
        "[role='menu'] [role='menuitem'], "
        "[role='listbox'] [role='option']"
    )

    escludi = {"seleziona", "cerca", "colore", "colori", "chiudi", "annulla", "salva", "fatto", "conferma", "avanti", "indietro"}
    scelto = None

    try:
        voci = page.locator(voci_sel).all()
    except Exception:
        voci = []

    for v in voci:
        try:
            if not v.is_visible(timeout=600):
                continue
            txt = (v.inner_text(timeout=800) or "").strip()
            aria = (v.get_attribute("aria-checked") or v.get_attribute("data-state") or "").lower()
        except Exception:
            continue
        low_txt = txt.lower()
        righe = [r.strip() for r in txt.split("\n") if r.strip()]
        if not righe:
            continue
        prima = righe[0]
        if prima.lower() in escludi:
            continue
        if "consigliat" in low_txt or "suggerit" in low_txt or "recommended" in low_txt:
            try:
                if aria not in {"true", "checked"}:
                    _clicca_elemento(page, v)
                scelto = prima
                pausa(0.8, 1.4)
                break
            except Exception:
                continue

    if not scelto:
        for v in voci:
            try:
                if not v.is_visible(timeout=600):
                    continue
                aria = (v.get_attribute("aria-checked") or v.get_attribute("data-state") or "").lower()
                if aria in {"true", "checked"}:
                    txt = (v.inner_text(timeout=800) or "").strip()
                    righe = [r.strip() for r in txt.split("\n") if r.strip()]
                    if righe and righe[0].lower() not in escludi:
                        scelto = righe[0]
                        break
            except Exception:
                continue

    if not scelto:
        for v in voci:
            try:
                if not v.is_visible(timeout=600):
                    continue
                txt = (v.inner_text(timeout=800) or "").strip()
            except Exception:
                continue
            righe = [r.strip() for r in txt.split("\n") if r.strip()]
            if not righe:
                continue
            prima_riga = righe[0]
            low_r = prima_riga.lower()
            if low_r in escludi or any(low_r.startswith(p) for p in ("seleziona ", "cerca ")):
                continue
            try:
                _clicca_elemento(page, v)
                scelto = prima_riga
                pausa(0.8, 1.4)
                break
            except Exception:
                continue

    _chiudi_menu_aperto(page)

    if not scelto:
        valore_dopo = _leggi_testo_campo(page, SEL["color"], "Colori") or _leggi_testo_campo(page, SEL["color"], "Colore")
        if valore_dopo:
            scelto = valore_dopo

    if not scelto:
        raise RuntimeError("Impossibile impostare il campo obbligatorio 'Colori' sul valore consigliato.")

    log(f"Colori impostato su: '{scelto}'")
    pausa(1.2, 2.0)


def scegli_menu(page, sel_in, nome_campo, val, cerca=False, obbligatorio=False):
    val_clean = (val or "").strip()
    if nome_campo.lower() == "brand" and not val_clean:
        log("Campo Brand assente sull'originale: lascio vuoto senza aggiungere nulla.")
        return

    if not val_clean and not obbligatorio:
        log(f"Campo {nome_campo} assente sull'originale: lascio vuoto senza aggiungere nulla.")
        return

    is_taglia = nome_campo.lower() in {"taglia", "size"}
    if is_taglia and val_clean:
        m_num = re.search(r"\b(\d{2,3})\b", val_clean)
        if m_num:
            val_clean = m_num.group(1)

    log(f"Imposto {nome_campo}: '{val_clean or '(prima voce disponibile)'}'...")
    selettori_campo = (
        f"{sel_in}, "
        f"button:has-text('{nome_campo}'):visible, "
        f"input[placeholder*='{nome_campo}']:visible, "
        f"[aria-label*='{nome_campo}']:visible"
    )
    campo = page.locator(selettori_campo).first
    try:
        if not campo.is_visible(timeout=2000):
            log(f"Campo {nome_campo} non previsto/visibile per questa categoria: salto.")
            return
    except Exception:
        log(f"Campo {nome_campo} non previsto/visibile per questa categoria: salto.")
        return

    _clicca_elemento(page, campo)
    pausa(1.5, 2.5)

    varianti = []
    if val_clean:
        varianti.append(val_clean)
        for parte in re.split(r"[/|()\-]", val_clean):
            p_trim = parte.strip()
            if p_trim and p_trim.lower() not in {x.lower() for x in varianti}:
                varianti.append(p_trim)

    if cerca and val_clean:
        inp_ric = page.locator(
            "[data-radix-popper-content-wrapper] input:visible, "
            "[role='menu'] input:visible, "
            "[role='dialog'] input:visible, "
            "input[type='search']:visible"
        ).first
        try:
            if inp_ric.is_visible(timeout=1500):
                inp_ric.click()
                inp_ric.fill("")
                inp_ric.type(val_clean, delay=60)
                pausa(1.5, 2.5)
        except Exception:
            pass

    voci_sel = (
        "[data-radix-popper-content-wrapper] [role='menuitem'], "
        "[data-radix-popper-content-wrapper] [role='option'], "
        "[data-radix-popper-content-wrapper] [role='button'], "
        "[data-radix-popper-content-wrapper] li, "
        "[data-radix-popper-content-wrapper] .web_ui__Cell__cell, "
        "[data-radix-popper-content-wrapper] label, "
        "[role='dialog'] [role='button'], "
        "[role='dialog'] .web_ui__Cell__cell, "
        "[role='dialog'] li, "
        "[role='dialog'] label, "
        "[role='menu'] [role='menuitem'], "
        "[role='listbox'] [role='option']"
    )

    try:
        voci = page.locator(voci_sel).all()
    except Exception:
        voci = []

    escludi = {
        "seleziona", "cerca", "taglia", "colore", "colori", "brand", "marca",
        "condizioni", "chiudi", "annulla", "salva", "fatto", "conferma", "avanti", "indietro"
    }

    scelto = None
    if varianti:
        for target_v in varianti:
            t_low = target_v.lower()
            for v in voci:
                try:
                    if not v.is_visible(timeout=600):
                        continue
                    txt_intero = (v.inner_text(timeout=800) or "").strip()
                except Exception:
                    continue
                righe = [r.strip() for r in txt_intero.split("\n") if r.strip()]
                if not righe:
                    continue
                prima_riga = righe[0]
                if prima_riga.lower() in escludi or prima_riga.lower().startswith("usa "):
                    continue
                if prima_riga.lower() == t_low:
                    try:
                        _clicca_elemento(page, v)
                        scelto = prima_riga
                        break
                    except Exception:
                        continue
            if scelto:
                break

        if not scelto:
            for target_v in varianti:
                t_low = target_v.lower()
                for v in voci:
                    try:
                        if not v.is_visible(timeout=600):
                            continue
                        txt_intero = (v.inner_text(timeout=800) or "").strip()
                    except Exception:
                        continue
                    righe = [r.strip() for r in txt_intero.split("\n") if r.strip()]
                    if not righe:
                        continue
                    prima_riga = righe[0]
                    p_low = prima_riga.lower()
                    if p_low in escludi or p_low.startswith("usa ") or any(p_low.startswith(x) for x in ("seleziona ", "cerca ")):
                        continue
                    if re.search(rf"(?<!\d){re.escape(t_low)}(?!\d)", p_low):
                        try:
                            _clicca_elemento(page, v)
                            scelto = prima_riga
                            break
                        except Exception:
                            continue
                if scelto:
                    break

    if not scelto and obbligatorio:
        try:
            voci_obbl = page.locator(voci_sel).all()
        except Exception:
            voci_obbl = []
        for v in voci_obbl:
            try:
                if not v.is_visible(timeout=600):
                    continue
                txt_intero = (v.inner_text(timeout=800) or "").strip()
            except Exception:
                continue
            righe = [r.strip() for r in txt_intero.split("\n") if r.strip()]
            if not righe:
                continue
            testo_v = righe[0]
            low_v = testo_v.lower()
            if low_v in escludi or any(low_v.startswith(p) for p in ("seleziona ", "cerca ", "usa ")):
                continue
            try:
                _clicca_elemento(page, v)
                scelto = testo_v
                break
            except Exception:
                continue

    _chiudi_menu_aperto(page)

    if not scelto:
        if obbligatorio:
            raise RuntimeError(f"Impossibile impostare il campo obbligatorio '{nome_campo}' ('{val_clean}').")
        log(f"Opzione '{val_clean}' non trovata per '{nome_campo}': lascio vuoto senza aggiungere altro.")
        return

    log(f"{nome_campo} selezionato: '{scelto}'")
    pausa(1.5, 2.5)


def seleziona_condizioni_ottime(page):
    log("Imposto Condizioni fisse su 'Ottime'...")
    selettori_status = (
        "[data-testid='status-select-dropdown-input'], "
        "button#status, "
        "button#condition, "
        "button:has-text('Condizioni'), "
        "button:has-text('Seleziona le condizioni'), "
        "[aria-label*='Condizioni']"
    )
    campo = page.locator(selettori_status).first
    try:
        if not campo.is_visible(timeout=2000):
            log("Campo Condizioni non visibile per questa categoria: salto.")
            return
    except Exception:
        log("Campo Condizioni non visibile per questa categoria: salto.")
        return

    _clicca_elemento(page, campo)
    pausa(1.5, 2.5)

    pop = page.locator("[data-radix-popper-content-wrapper], [role='menu'], [role='listbox']").first
    try:
        voci = pop.locator("[role='menuitem'], [role='option'], [role='button'], li, .web_ui__Cell__cell, label").all()
    except Exception:
        voci = []

    cliccato = False
    for v in voci:
        try:
            if not v.is_visible(timeout=600):
                continue
            prima_riga = ((v.inner_text(timeout=800) or "").split("\n")[0]).strip()
            if prima_riga == "Ottime":
                _clicca_elemento(page, v)
                cliccato = True
                break
        except Exception:
            continue

    if cliccato:
        log("Condizioni selezionate: 'Ottime'")
        pausa(1.5, 2.5)
    else:
        log("Uso tastiera per selezionare la 3a voce ('Ottime')...")
        for _ in range(3):
            page.keyboard.press("ArrowDown")
            time.sleep(0.3)
        page.keyboard.press("Enter")
        log("Condizioni confermate tramite tastiera: 'Ottime'")
        pausa(1.5, 2.5)


def _deduci_categorie_da_titolo(titolo_hint):
    t = (titolo_hint or "").lower()
    if not t:
        return []
    genere = "Uomo" if "uomo" in t else ("Bambini" if "bambin" in t else "Donna")

    mappa_parole = [
        (("maglion", "pullover", "cardigan", "felpa"), "Maglioni"),
        (("t-shirt", "maglietta", "top", "canotta"), "Magliette"),
        (("camici",), "Camicie"),
        (("pantalon", "jeans", "leggings"), "Pantaloni"),
        (("gonn",), "Gonne"),
        (("vestit", "abit"), "Vestiti"),
        (("giacc", "giubbott", "cappott", "piumin"), "Giacche"),
        (("scarp", "sneaker", "stival", "sandal"), "Scarpe"),
        (("bors", "zain", "portafogl"), "Borse"),
        (("libr", "romanzo", "fumett", "cd", "dvd"), "CD"),
    ]
    for chiavi, nome_cat in mappa_parole:
        if any(k in t for k in chiavi):
            if nome_cat == "CD":
                return ["CD"]
            return [genere, nome_cat]

    parole = [p for p in re.findall(r"[a-zàèéìòù]{4,}", t) if p not in {"uomo", "donna", "bambino", "bambina", "nuovo", "nuova", "ottime", "taglia"}]
    if parole:
        return [genere, parole[0].capitalize()]
    return []


def seleziona_categorie(page, categorie, titolo_hint=""):
    cats = [c.strip() for c in (categorie or []) if str(c or "").strip()]
    if not cats:
        cats = _deduci_categorie_da_titolo(titolo_hint)
        if cats:
            log(f"Categoria assente nell'archivio: dedotta dal titolo -> {cats}")

    if not cats:
        raise RuntimeError("Categoria mancante sull'annuncio originale e non deducibile dal titolo.")

    target = cats[-1].strip()
    if target.lower() == "libri":
        target = "CD"
        log("Categoria 'Libri' sostituita con 'CD' per evitare campi ISBN bloccanti.")

    percorso_low = " ".join(c.lower() for c in cats)
    titolo_low = (titolo_hint or "").lower()
    ramo_preferito = ""
    if "donna" in percorso_low or any(w in titolo_low for w in ("donna", "gonna", "vestito", "abito", "premaman", "curve")):
        ramo_preferito = "donna"
    elif "uomo" in percorso_low or "uomo" in titolo_low:
        ramo_preferito = "uomo"
    elif "bambin" in percorso_low or "bambin" in titolo_low:
        ramo_preferito = "bambin"
    elif len(cats) > 1:
        ramo_preferito = cats[0].strip().lower()

    log(f"Apro il menu categoria per cercare e cliccare: '{target}'" + (f" (ramo: {ramo_preferito})" if ramo_preferito else "") + "...")
    campo_cat = page.locator(SEL["cat"]).first
    campo_cat.wait_for(state="visible", timeout=10000)
    _clicca_elemento(page, campo_cat)
    pausa(1.5, 2.5)

    voci_sel = (
        "[data-radix-popper-content-wrapper] [role='menuitem'], "
        "[data-radix-popper-content-wrapper] [role='option'], "
        "[data-radix-popper-content-wrapper] [role='button'], "
        "[data-radix-popper-content-wrapper] li, "
        "[data-radix-popper-content-wrapper] .web_ui__Cell__cell, "
        "[role='dialog'] [role='button'], "
        "[role='dialog'] .web_ui__Cell__cell, "
        "[role='dialog'] li, "
        "[role='menu'] [role='menuitem'], "
        "[role='listbox'] [role='option']"
    )

    def _trova_input_ricerca():
        for s in [
            "[data-radix-popper-content-wrapper] input",
            "[role='dialog'] input",
            "[role='menu'] input",
            "input[type='search']",
            "input[placeholder*='Cerca']",
            "input[placeholder*='cerca']",
        ]:
            try:
                loc = page.locator(s).first
                if loc.is_visible(timeout=800):
                    return loc
            except Exception:
                continue
        return None

    def _clicca_voce_corrispondente(nome):
        try:
            voci = page.locator(voci_sel).all()
        except Exception:
            voci = []
        nome_low = (nome or "").strip().lower()
        parole = [p.lower() for p in re.findall(r"\w+", nome or "") if len(p) > 2]
        escludi = {"seleziona", "cerca", "categoria", "categorie", "chiudi", "annulla", "salva", "fatto", "conferma", "avanti", "indietro"}

        candidati_esatti = []
        candidati_parziali = []
        candidati_generici = []

        for v in voci:
            try:
                if not v.is_visible(timeout=500):
                    continue
                righe = [r.strip() for r in (v.inner_text(timeout=800) or "").split("\n") if r.strip()]
            except Exception:
                continue
            if not righe:
                continue
            prima = righe[0].lower()
            completa = " ".join(righe).lower()
            if prima in escludi or any(prima.startswith(p) for p in ("seleziona ", "cerca ")):
                continue

            ha_ramo = bool(ramo_preferito and ramo_preferito in completa)
            if nome_low and (prima == nome_low or nome_low in prima or nome_low in completa):
                candidati_esatti.append((0 if ha_ramo else 1, v, righe))
            elif parole and all(p in completa for p in parole):
                candidati_parziali.append((0 if ha_ramo else 1, v, righe))
            else:
                candidati_generici.append((0 if ha_ramo else 1, v, righe))

        for lista in (candidati_esatti, candidati_parziali, candidati_generici):
            if not lista:
                continue
            lista.sort(key=lambda item: item[0])
            for _, v, righe in lista:
                try:
                    _clicca_elemento(page, v)
                    return " › ".join(righe)
                except Exception:
                    continue

        return None

    inp_ricerca = _trova_input_ricerca()
    tentativi_ricerca = [target]
    if " " in target:
        prima_parola = target.split()[0]
        if prima_parola.lower() not in {t.lower() for t in tentativi_ricerca}:
            tentativi_ricerca.append(prima_parola)
    if "pantalon" not in target.lower():
        tentativi_ricerca.append("Pantaloni")

    risultato = None
    if inp_ricerca:
        for term in tentativi_ricerca:
            log(f"Cerco '{term}' nel menu categoria...")
            try:
                inp_ricerca.click()
                inp_ricerca.fill("")
                inp_ricerca.type(term, delay=60)
                pausa(1.8, 2.5)
            except Exception:
                pass
            risultato = _clicca_voce_corrispondente(target) or _clicca_voce_corrispondente(term)
            if risultato:
                log(f"Cliccato risultato categoria: '{risultato}'")
                pausa(1.2, 2.0)
                inp_dopo = _trova_input_ricerca()
                if inp_dopo and target.lower() not in risultato.lower():
                    try:
                        inp_dopo.click()
                        inp_dopo.fill("")
                        inp_dopo.type(target, delay=60)
                        pausa(1.5, 2.0)
                        sub = _clicca_voce_corrispondente(target)
                        if sub:
                            log(f"Cliccata sottocategoria: '{sub}'")
                            pausa(1.0, 1.5)
                    except Exception:
                        pass
                break
    else:
        for term in tentativi_ricerca:
            risultato = _clicca_voce_corrispondente(term)
            if risultato:
                log(f"Categoria cliccata: '{risultato}'")
                pausa(1.2, 2.0)
                break

    _chiudi_menu_aperto(page)

    if not risultato:
        raise RuntimeError(f"Categoria '{target}' non trovata.")

    try:
        testo_finale_cat = (campo_cat.inner_text(timeout=2000) or "").strip()
    except Exception:
        testo_finale_cat = risultato
    log(f"Conferma visiva campo Categoria: '{testo_finale_cat}'")


def _errori_rossi_visibili(page):
    return _valuta_js_sicura(
        page,
        """() => {
            const msgs = [];
            const sel = [
                "[data-testid*='error']",
                "[class*='error']",
                "[class*='Error']",
                "[role='alert']",
                ".web_ui__FormField__error",
                ".c-input__error-message"
            ].join(", ");
            const errNodes = Array.from(document.querySelectorAll(sel));
            for (const el of errNodes) {
                const rect = el.getBoundingClientRect();
                const cs = window.getComputedStyle(el);
                if (rect.width <= 0 || rect.height <= 0) continue;
                if (cs.display === "none" || cs.visibility === "hidden" || parseFloat(cs.opacity || "1") === 0) continue;
                const txt = (el.innerText || "").trim();
                if (!txt || txt.length > 220) continue;
                const col = (cs.color || "").replace(/\\s+/g, "");
                const mRgb = col.match(/^rgba?\\((\\d+),(\\d+),(\\d+)/i);
                let isRed = false;
                if (mRgb) {
                    const r = parseInt(mRgb[1], 10);
                    const g = parseInt(mRgb[2], 10);
                    const b = parseInt(mRgb[3], 10);
                    if (r >= 150 && g <= 90 && b <= 90) isRed = true;
                }
                const hasErrWord = /errore|error|obbligator|mancant|invalid|non valid|richiest|impossibil/i.test(txt);
                if ((isRed || hasErrWord) && !msgs.includes(txt)) {
                    msgs.push(txt);
                }
            }
            return msgs;
        }""",
    ) or []


def _check_e_ripara_campi_obbligatori(page, dati):
    log("Eseguo check finale dei campi obbligatori prima di pubblicare...")
    det = dati.get("dettagli") or {}
    prezzo = (dati.get("prezzo_calcolato") or dati.get("prezzo") or "").strip()
    titolo_hint = dati.get("titolo") or ""

    if _campo_visibile(page, SEL["cat"], "Categoria") and not _leggi_testo_campo(page, SEL["cat"], "Categoria"):
        seleziona_categorie(page, dati.get("categorie") or [], titolo_hint=titolo_hint)

    if det.get("brand") and _campo_visibile(page, SEL["brand"], "Brand") and not _leggi_testo_campo(page, SEL["brand"], "Brand"):
        scegli_menu(page, SEL["brand"], "Brand", det.get("brand"), cerca=True, obbligatorio=False)

    if _campo_visibile(page, SEL["size"], "Taglia") and not _leggi_testo_campo(page, SEL["size"], "Taglia"):
        taglia_val = _ottieni_taglia_articolo(dati, titolo_hint)
        scegli_menu(page, SEL["size"], "Taglia", taglia_val, cerca=False, obbligatorio=True)

    if _campo_visibile(page, SEL["status"], "Condizioni") and not _leggi_testo_campo(page, SEL["status"], "Condizioni"):
        seleziona_condizioni_ottime(page)

    if _campo_visibile(page, SEL["color"], "Colori") and not _leggi_testo_campo(page, SEL["color"], "Colori"):
        seleziona_colore(page)

    seleziona_pacco_piccolo(page)

    inp_prezzo = page.locator("input[name='price']").first
    val_prezzo = ""
    try:
        if inp_prezzo.is_visible(timeout=1500):
            val_prezzo = (inp_prezzo.input_value(timeout=1500) or "").strip()
    except Exception:
        pass
    if not val_prezzo:
        if not prezzo:
            raise RuntimeError("Prezzo mancante: impossibile completare i campi obbligatori.")
        log(f"Reinserisco il prezzo mancante: {prezzo} euro...")
        inp_prezzo.fill(prezzo)
        pausa(1.0, 1.5)

    errori = _errori_rossi_visibili(page)
    if errori:
        log(f"Rilevati messaggi/errori in rosso prima del caricamento: {errori}. Tento correzione...")
        for err in errori:
            low_e = err.lower()
            if "categor" in low_e and _campo_visibile(page, SEL["cat"], "Categoria"):
                seleziona_categorie(page, dati.get("categorie") or [], titolo_hint=titolo_hint)
            elif ("brand" in low_e or "marca" in low_e) and det.get("brand") and _campo_visibile(page, SEL["brand"], "Brand"):
                scegli_menu(page, SEL["brand"], "Brand", det.get("brand"), cerca=True, obbligatorio=False)
            elif ("tagli" in low_e or "size" in low_e) and _campo_visibile(page, SEL["size"], "Taglia"):
                scegli_menu(page, SEL["size"], "Taglia", _ottieni_taglia_articolo(dati, titolo_hint), cerca=False, obbligatorio=True)
            elif "condizion" in low_e and _campo_visibile(page, SEL["status"], "Condizioni"):
                seleziona_condizioni_ottime(page)
            elif ("color" in low_e) and _campo_visibile(page, SEL["color"], "Colori"):
                seleziona_colore(page)
            elif ("pacco" in low_e or "spedizion" in low_e):
                seleziona_pacco_piccolo(page)
            elif "prezz" in low_e and prezzo:
                try:
                    inp_prezzo.fill(prezzo)
                    pausa(0.8, 1.2)
                except Exception:
                    pass
        pausa(1.0, 1.5)


def ricarica_annuncio(page, dati):
    log(f">>> AVVIO RICARICAMENTO: '{dati.get('titolo', '')}' (ID {dati.get('item_id', '')})")
    vai_a(page, f"{VINTED_URL}/items/new")
    pausa(2.5, 4.0)
    _gestisci_errore_sistema_vinted(page)

    if _pagina_richiede_login(page.url) or _pagina_ha_pulsanti_login(page):
        raise RuntimeError(f"Avviso login: reindirizzato alla pagina di login su /items/new ({page.url}).")

    foto_pronte = prepara_immagini_per_upload(dati.get("immagini") or [])
    if foto_pronte:
        log(f"Carico {len(foto_pronte)} foto tramite input file...")
        file_input = page.locator("input[type='file']").first
        file_input.set_input_files(foto_pronte)
        pausa(2.5, 4.0)

    titolo = (dati.get("titolo") or "").strip()
    if titolo:
        inp_tit = page.locator("input[name='title'], input[data-testid='title-input'], #title").first
        if inp_tit.is_visible(timeout=2000):
            inp_tit.fill(titolo)
            pausa(0.8, 1.5)

    descrizione = (dati.get("descrizione") or "").strip()
    if descrizione:
        inp_desc = page.locator("textarea[name='description'], textarea[data-testid='description-input'], #description").first
        if inp_desc.is_visible(timeout=2000):
            inp_desc.fill(descrizione)
            pausa(0.8, 1.5)

    det = dati.get("dettagli") or {}
    seleziona_categorie(page, dati.get("categorie") or [], titolo_hint=titolo)

    if det.get("brand"):
        scegli_menu(page, SEL["brand"], "Brand", det.get("brand"), cerca=True, obbligatorio=False)

    taglia_val = _ottieni_taglia_articolo(dati, titolo)
    if taglia_val:
        scegli_menu(page, SEL["size"], "Taglia", taglia_val, cerca=False, obbligatorio=True)

    seleziona_condizioni_ottime(page)
    seleziona_colore(page, det.get("color"))
    seleziona_pacco_piccolo(page)

    prezzo = (dati.get("prezzo_calcolato") or dati.get("prezzo") or "").strip()
    if prezzo:
        inp_price = page.locator("input[name='price'], input[data-testid='price-input'], #price").first
        if inp_price.is_visible(timeout=2000):
            inp_price.fill(prezzo)
            pausa(1.0, 1.8)

    _check_e_ripara_campi_obbligatori(page, dati)

    btn_pubblica = page.locator(
        "button[data-testid='upload-item-submit-button'], "
        "button:has-text('Carica'), "
        "button:has-text('Pubblica')"
    ).first
    btn_pubblica.wait_for(state="visible", timeout=10000)
    log("Clicco sul pulsante per pubblicare il nuovo annuncio...")
    _clicca_elemento(page, btn_pubblica)
    pausa(4.0, 6.0)

    url_nuovo = (page.url or "").split("?")[0]
    m_nuovo = re.search(r"/items/(\d+)", url_nuovo)
    if not m_nuovo:
        try:
            a_item = page.locator("a[href*='/items/']").first
            href_c = a_item.get_attribute("href") or ""
            m_nuovo = re.search(r"/items/(\d+)", href_c)
            if m_nuovo:
                url_nuovo = href_c if href_c.startswith("http") else f"{VINTED_URL}/items/{m_nuovo.group(1)}"
        except Exception:
            pass

    if not m_nuovo:
        raise RuntimeError(f"Impossibile confermare la pubblicazione del nuovo annuncio (URL attuale: {page.url})")

    nuovo_id = m_nuovo.group(1)
    log(f"Nuovo annuncio pubblicato con successo! Nuovo ID: {nuovo_id} ({url_nuovo})")
    return nuovo_id, url_nuovo


def _formatta_eta_dettagliata(iso_str):
    dt = datetime.fromisoformat(str(iso_str))
    delta = max(timedelta(0), datetime.now() - dt)
    giorni = delta.days
    ore, resto = divmod(delta.seconds, 3600)
    minuti = resto // 60
    return giorni, ore, minuti, delta.total_seconds() / 86400.0


def main():
    log("--- AVVIO BOT VINTED ---")
    db = carica_db()
    browser_tipo, _ = _scegli_browser_disponibile()
    nome_browser_ui = "Microsoft Edge" if browser_tipo == "edge" else "Google Chrome"
    porta = _trova_porta_libera(9222)

    log(f"Avvio {nome_browser_ui} per profilo '{PROFILO_ATTIVO}' sulla porta {porta}...")
    if not _avvia_chrome_nativo(porta, browser_tipo):
        raise RuntimeError(f"{nome_browser_ui} non trovato. Verifica che il browser sia installato su Windows.")
    pausa(2.5, 4.0)

    log(f"Collego Playwright a {nome_browser_ui} sulla porta {porta}...")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{porta}")
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = check_login(ctx)

        links = raccogli_tutti_annunci(page, ARMADIO)
        log(f"Scansione armadio completata: {len(links)} annunci disponibili trovati.")
        pulisci_articoli_venduti(db, links)

        tot = len(links)
        ricaricati_nel_ciclo = 0

        for idx, url in enumerate(links, start=1):
            item_id = get_id(url)
            log(f"Verifica {idx}/{tot}: ID {item_id} ({url})")

            try:
                if item_id not in db:
                    dati = estrai_dati_base(page, url, leggi_edit=True)
                    if dati.get("venduto"):
                        continue
                    data_reale = dati.get("data_inserimento") or ""
                    if not data_reale:
                        raise RuntimeError(f"Avviso data: data di caricamento reale assente per ID {item_id}.")
                    db[item_id] = {
                        "item_id": item_id,
                        "url": url,
                        "titolo": dati.get("titolo", ""),
                        "descrizione": dati.get("descrizione", ""),
                        "prezzo": dati.get("prezzo", ""),
                        "prezzo_calcolato": dati.get("prezzo_calcolato", _calcola_prezzo_profilo(dati.get("prezzo"))),
                        "categorie": dati.get("categorie", []),
                        "dettagli": dati.get("dettagli", {}),
                        "pacco_forzato": PACCO_FORZATO,
                        "immagini": dati.get("immagini", []),
                        "data_inserimento": data_reale,
                    }
                    salva_db(db)
                    pausa(2.0, 3.8)
                    continue

                record = db[item_id]
                data_str = (record.get("data_inserimento") or "").strip()
                if not data_str:
                    dati_agg = estrai_dati_base(page, url, leggi_edit=True)
                    if dati_agg.get("venduto"):
                        db.pop(item_id, None)
                        salva_db(db)
                        continue
                    data_str = (dati_agg.get("data_inserimento") or "").strip()
                    if not data_str:
                        raise RuntimeError(f"Avviso data: data di caricamento reale assente in archivio e sulla pagina per ID {item_id}.")
                    record["data_inserimento"] = data_str
                    salva_db(db)

                try:
                    gg, ore, min_i, eta_giorni = _formatta_eta_dettagliata(data_str)
                except Exception as e:
                    raise RuntimeError(f"Avviso data: formato data non valido ('{data_str}') per ID {item_id}: {e}")

                log(
                    f"ID {item_id}: eta' stimata {gg} giorni, {ore} ore e {min_i} minuti "
                    f"(soglia: {GIORNI} giorni)."
                )

                if eta_giorni >= GIORNI:
                    if ricaricati_nel_ciclo >= MAX_RELIST_CICLO:
                        log(
                            f"[AVVISO LIMITE] Raggiunto il limite di {MAX_RELIST_CICLO} ripubblicazioni "
                            f"per questo ciclo; fermo i relist per sicurezza anti-bot."
                        )
                        break

                    dati_correnti = estrai_dati_base(page, url, leggi_edit=not bool(record.get("dettagli")))
                    if dati_correnti.get("venduto"):
                        db.pop(item_id, None)
                        salva_db(db)
                        continue

                    prezzo_base = dati_correnti.get("prezzo") or record.get("prezzo", "")
                    if not prezzo_base:
                        raise RuntimeError(f"Avviso prezzo: prezzo assente per ID {item_id}; salto l'articolo.")
                    prezzo_calc = _calcola_prezzo_profilo(prezzo_base)

                    dati_relist = {
                        "item_id": item_id,
                        "titolo": dati_correnti.get("titolo") or record.get("titolo", ""),
                        "descrizione": dati_correnti.get("descrizione") or record.get("descrizione", ""),
                        "prezzo": prezzo_base,
                        "prezzo_calcolato": prezzo_calc,
                        "categorie": dati_correnti.get("categorie") or record.get("categorie", []),
                        "dettagli": dati_correnti.get("dettagli") or record.get("dettagli", {}),
                        "immagini": dati_correnti.get("immagini") or record.get("immagini", []),
                    }

                    nuovo_id, url_nuovo = ricarica_annuncio(page, dati_relist)
                    elimina_annuncio(page, url)

                    db.pop(item_id, None)
                    db[nuovo_id] = {
                        "item_id": nuovo_id,
                        "url": url_nuovo,
                        "titolo": dati_relist["titolo"],
                        "descrizione": dati_relist["descrizione"],
                        "prezzo": dati_relist["prezzo"],
                        "prezzo_calcolato": dati_relist["prezzo_calcolato"],
                        "categorie": dati_relist["categorie"],
                        "dettagli": dati_relist["dettagli"],
                        "pacco_forzato": PACCO_FORZATO,
                        "immagini": dati_relist["immagini"],
                        "data_inserimento": datetime.now().isoformat(),
                    }
                    salva_db(db)
                    ricaricati_nel_ciclo += 1
                    log(f"ARTICOLO {item_id} -> {nuovo_id} RICARICATO E AGGIORNATO NEL DATABASE!")
                    pausa(4.5, 8.0)
                else:
                    pausa(2.0, 4.0)
            except Exception as e:
                log(f"[ERRORE ARTICOLO {item_id}] {e} -> Salto e continuo con il prossimo.")
                pausa(2.5, 4.5)

        log("--- ESECUZIONE BOT VINTED COMPLETATA ---")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"[ERRORE CRITICO AVVIO/CHIUSURA] {e}")
        sys.exit(1)