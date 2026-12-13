import atexit
import ctypes
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
TARGET_SCRIPT = BASE_DIR / "vinted_relist.py"
LARGHEZZA = 78


class WinConsole:
    """Gestisce attributi colore nativi Windows e ripristino console."""

    def __init__(self):
        self.is_win = os.name == "nt"
        self.h = None
        self.orig_attr = 0x07
        if self.is_win:
            try:
                self.k32 = ctypes.windll.kernel32
                self.h = self.k32.GetStdHandle(-11)
                info = ctypes.create_string_buffer(22)
                if self.k32.GetConsoleScreenBufferInfo(self.h, info):
                    self.orig_attr = int.from_bytes(info.raw[8:10], "little")
            except Exception:
                self.h = None

    def is_light_bg(self):
        bg = (self.orig_attr >> 4) & 0x0F
        return bg in (7, 8, 11, 14, 15)

    def set_color(self, fg, bg=None):
        if not self.h:
            return
        if bg is None:
            bg = (self.orig_attr >> 4) & 0x0F
        self.k32.SetConsoleTextAttribute(self.h, (bg << 4) | (fg & 0x0F))

    def reset(self):
        if self.h:
            self.k32.SetConsoleTextAttribute(self.h, self.orig_attr)


CON = WinConsole()
IO_LOCK = threading.Lock()

if CON.is_light_bg():
    C_TITOLO = 1
    C_VERDE = 2
    C_ROSSO = 4
    C_GIALLO = 6
    C_GRIGIO = 8
    C_TESTO = 0
else:
    C_TITOLO = 11
    C_VERDE = 10
    C_ROSSO = 12
    C_GIALLO = 14
    C_GRIGIO = 8
    C_TESTO = 7

PROFILO_ATTIVO = "default"
PROC_CORRENTE = None


def _risolvi_profilo():
    if len(sys.argv) > 1 and str(sys.argv[1]).strip():
        return str(sys.argv[1]).strip()
    env_p = os.environ.get("VINTED_PROFILE", "").strip()
    return env_p or "default"


def _risolvi_interprete():
    if shutil.which("py"):
        return ["py", "-3", "-u"]
    return [sys.executable or "python", "-u"]


def _pulisci_testo(txt):
    s = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", txt or "")
    s = re.sub(r"\x1b\][^\x07]*\x07", "", s)
    s = re.sub(r"\[(?:0|1|22|30|31|32|33|34|35|36|37|90|91|92|93|94|95|96|97|107)m", "", s)
    s = re.sub(r"\[[0-9]+[GKJ]", "", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return s.rstrip("\r\n")


def _formatta_durata(secondi):
    sec = max(0, int(secondi))
    mins, secs = divmod(sec, 60)
    return f"{mins:02d}:{secs:02d}"


def _larghezza_console_sicura():
    try:
        cols = shutil.get_terminal_size(fallback=(78, 24)).columns
        return max(42, min(LARGHEZZA, cols - 2))
    except Exception:
        return 58


def _costruisci_riga_stato(inizio, completati, totale):
    durata = _formatta_durata(time.time() - inizio)
    pct = int((completati / totale) * 100) if totale > 0 else 0
    pct = max(0, min(100, pct))
    larg_barra = 12
    pieni = int(round((pct / 100.0) * larg_barra))
    pieni = max(0, min(larg_barra, pieni))
    barra = "#" * pieni + "-" * (larg_barra - pieni)
    return f"TEMPO: {durata} | [{barra}] {completati}/{totale} ({pct}%)"


def _pulisci_riga_corrente_unlocked():
    larg = _larghezza_console_sicura()
    sys.stdout.write("\r" + (" " * larg) + "\r")
    sys.stdout.flush()


def _disegna_stato_unlocked(stato):
    if not stato["attivo"]:
        return
    larg = _larghezza_console_sicura()
    riga = _costruisci_riga_stato(stato["inizio"], stato["completati"], stato["totale"])
    riga_troncata = riga[:larg].ljust(larg)
    sys.stdout.write("\r")
    CON.set_color(C_TITOLO)
    sys.stdout.write(riga_troncata)
    CON.reset()
    sys.stdout.flush()


def _stampa_colorata(testo, fg=None, bg=None, end="\n", stato=None):
    with IO_LOCK:
        if stato is not None and stato["attivo"]:
            _pulisci_riga_corrente_unlocked()
        if fg is not None:
            CON.set_color(fg, bg)
        sys.stdout.write(testo + end)
        sys.stdout.flush()
        CON.reset()
        if stato is not None and stato["attivo"]:
            _disegna_stato_unlocked(stato)


def _stampa_banner(titolo, bordo="="):
    linea = bordo * _larghezza_console_sicura()
    larg = len(linea)
    print()
    _stampa_colorata(linea, fg=C_TITOLO)
    _stampa_colorata(f"{titolo:^{larg}}", fg=C_TITOLO)
    _stampa_colorata(linea, fg=C_TITOLO)
    print()


def _stampa_riga_riepilogo(etichetta, valore, fg_valore=None):
    _stampa_colorata(f"  {etichetta:<22}", fg=C_TESTO, end="")
    _stampa_colorata(str(valore), fg=fg_valore if fg_valore is not None else C_TESTO)


def _loop_aggiorna_stato(stato):
    while not stato["stop"].is_set():
        time.sleep(1.0)
        if stato["stop"].is_set():
            break
        with IO_LOCK:
            if stato["attivo"]:
                _disegna_stato_unlocked(stato)


def _chiudi_chrome_profilo(profilo):
    if os.name != "nt":
        return
    nome_safe = re.sub(r"[^A-Za-z0-9_-]", "", profilo or "default") or "default"
    try:
        ps_cmd = (
            f"$procs = Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" -ErrorAction SilentlyContinue "
            f"| Where-Object {{ $_.CommandLine -match 'profili[\\\\/]{nome_safe}' -or $_.CommandLine -match '--user-data-dir=.*{nome_safe}' -or $_.CommandLine -match '9222' }}; "
            f"foreach ($p in $procs) {{ Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }}"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        pass


def _pulizia_uscita():
    global PROC_CORRENTE
    try:
        if PROC_CORRENTE is not None and PROC_CORRENTE.poll() is None:
            PROC_CORRENTE.terminate()
            PROC_CORRENTE.wait(timeout=3)
    except Exception:
        try:
            if PROC_CORRENTE is not None and PROC_CORRENTE.poll() is None:
                PROC_CORRENTE.kill()
        except Exception:
            pass
    _chiudi_chrome_profilo(PROFILO_ATTIVO)


atexit.register(_pulizia_uscita)


def main():
    global PROFILO_ATTIVO, PROC_CORRENTE
    PROFILO_ATTIVO = _risolvi_profilo()

    larg = _larghezza_console_sicura()
    sep = "=" * larg
    sep_sottile = "-" * larg
    _stampa_banner(f"MONITOR VINTED [{PROFILO_ATTIVO}]", bordo="=")

    if not TARGET_SCRIPT.exists():
        _stampa_colorata(f"[ERRORE] File non trovato -> {TARGET_SCRIPT}", fg=C_ROSSO)
        sys.exit(1)

    inizio = time.time()
    stato = {
        "inizio": inizio,
        "totale": 0,
        "completati": 0,
        "attivo": True,
        "stop": threading.Event(),
    }
    ricaricati = 0
    errori = []

    with IO_LOCK:
        _disegna_stato_unlocked(stato)

    t_barra = threading.Thread(target=_loop_aggiorna_stato, args=(stato,), daemon=True)
    t_barra.start()

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["VINTED_PROFILE"] = PROFILO_ATTIVO

    cmd = _risolvi_interprete() + [str(TARGET_SCRIPT), "--profilo", PROFILO_ATTIVO]
    PROC_CORRENTE = subprocess.Popen(
        cmd,
        cwd=str(BASE_DIR),
        stdin=sys.stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )

    codice = 1
    try:
        while True:
            riga = PROC_CORRENTE.stdout.readline()
            if riga == "" and PROC_CORRENTE.poll() is not None:
                break
            if not riga:
                time.sleep(0.15)
                continue

            pulita = _pulisci_testo(riga)
            if not pulita.strip():
                continue

            m_tot = re.search(r"Scansione armadio completata:\s*(\d+)\s+annunci", pulita)
            if m_tot:
                stato["totale"] = int(m_tot.group(1))

            m_f2 = re.search(r"Verifica\s+(\d+)/(\d+):", pulita)
            if m_f2:
                stato["totale"] = int(m_f2.group(2))
                stato["completati"] = max(stato["completati"], int(m_f2.group(1)) - 1)

            if "RICARICATO E AGGIORNATO" in pulita.upper():
                ricaricati += 1
                stato["completati"] = (
                    min(stato["totale"], stato["completati"] + 1)
                    if stato["totale"] > 0
                    else stato["completati"] + 1
                )

            if "ESECUZIONE BOT VINTED COMPLETATA" in pulita.upper() and stato["totale"] > 0:
                stato["completati"] = stato["totale"]

            is_nuova_fase = any(
                k in pulita
                for k in (
                    "Verifico se la sessione",
                    "Vado al tuo armadio",
                    "Scansione armadio completata:",
                )
            )
            is_nuovo_art = bool(re.search(r"Verifica\s+\d+/\d+:", pulita))
            is_avvio_relist = ">>> AVVIO RICARICAMENTO" in pulita

            if is_nuova_fase:
                _stampa_colorata("", stato=stato)
            elif is_nuovo_art:
                _stampa_colorata("", stato=stato)
                _stampa_colorata(sep_sottile, fg=C_GRIGIO, stato=stato)
            elif is_avvio_relist:
                _stampa_colorata("", stato=stato)

            is_err = any(
                k in pulita
                for k in (
                    "[ERRORE",
                    "Traceback",
                    "ModuleNotFoundError",
                    "RuntimeError",
                    "ValueError",
                    "FileNotFoundError",
                    "SyntaxError",
                    "IndentationError",
                )
            )
            is_ok = any(
                k in pulita
                for k in (
                    "RICARICATO E AGGIORNATO",
                    "cancellato con successo",
                    "Sessione attiva confermata",
                    "Nuovo annuncio pubblicato con successo",
                    "COMPLETATA",
                )
            )
            is_warn = any(
                k in pulita
                for k in (
                    "PAUSA LOGIN",
                    "[AVVISO",
                    "Categoria assente",
                    "Rilevati messaggi/errori",
                )
            )

            if is_err:
                errori.append(f"[{datetime.now().strftime('%H:%M:%S')}] {pulita}")
                _stampa_colorata(pulita, fg=C_ROSSO, stato=stato)
            elif is_ok:
                _stampa_colorata(pulita, fg=C_VERDE, stato=stato)
            elif is_warn or is_avvio_relist:
                _stampa_colorata(pulita, fg=C_GIALLO, stato=stato)
            elif "Attendo " in pulita:
                _stampa_colorata(pulita, fg=C_GRIGIO, stato=stato)
            elif is_nuovo_art:
                _stampa_colorata(pulita, fg=C_TITOLO, stato=stato)
            else:
                _stampa_colorata(pulita, fg=C_TESTO, stato=stato)
    except KeyboardInterrupt:
        errori.append(f"[{datetime.now().strftime('%H:%M:%S')}] Esecuzione interrotta dall'utente.")
        _stampa_colorata("\nInterruzione richiesta: chiudo il processo e il browser...", fg=C_GIALLO, stato=stato)
    finally:
        stato["attivo"] = False
        stato["stop"].set()
        with IO_LOCK:
            _pulisci_riga_corrente_unlocked()
        if PROC_CORRENTE is not None:
            try:
                if PROC_CORRENTE.poll() is None:
                    PROC_CORRENTE.terminate()
                    PROC_CORRENTE.wait(timeout=3)
            except Exception:
                pass
            if PROC_CORRENTE.stdout:
                try:
                    PROC_CORRENTE.stdout.close()
                except Exception:
                    pass
            codice = PROC_CORRENTE.wait()
            PROC_CORRENTE = None
        _chiudi_chrome_profilo(PROFILO_ATTIVO)

    totale = stato["totale"]
    completati = stato["completati"]
    durata_tot = _formatta_durata(time.time() - inizio)
    pct_tot = int((completati / totale) * 100) if totale > 0 else 0
    stato_finale = "COMPLETATO CON SUCCESSO" if codice == 0 else f"INTERROTTO CON ERRORE (Codice: {codice})"

    _stampa_banner("RIEPILOGO ESECUZIONE", bordo="=")
    _stampa_riga_riepilogo("Profilo:", PROFILO_ATTIVO, fg_valore=C_TITOLO)
    _stampa_riga_riepilogo("Durata totale:", durata_tot, fg_valore=C_TESTO)
    _stampa_riga_riepilogo("Annunci elaborati:", f"{completati}/{totale} ({pct_tot}%)", fg_valore=C_TESTO)
    _stampa_riga_riepilogo("Articoli ricaricati:", ricaricati, fg_valore=C_VERDE if ricaricati else C_TESTO)
    _stampa_riga_riepilogo("Errori riscontrati:", len(errori), fg_valore=C_ROSSO if errori else C_VERDE)
    for err in errori:
        _stampa_colorata(f"    - {err}", fg=C_ROSSO)
    _stampa_riga_riepilogo("Stato finale:", stato_finale, fg_valore=C_VERDE if codice == 0 else C_ROSSO)
    print()
    _stampa_colorata(sep, fg=C_TITOLO)
    print()

    if codice != 0:
        sys.exit(codice)


if __name__ == "__main__":
    main()