import os
import re
import sys
import time
import atexit
import shutil
import ctypes
import threading
import subprocess
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
TARGET_SCRIPT = BASE_DIR / "vinted_relist.py"
LARGHEZZA = 78


class WinConsole:
    """Gestisce attributi colore, larghezza buffer e ripristino della console Windows."""

    def __init__(self):
        self.is_win = (os.name == "nt")
        self.h = None
        self.orig_attr = 0x07
        if self.is_win:
            try:
                self.k32 = ctypes.windll.kernel32
                self.h = self.k32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
                info = ctypes.create_string_buffer(22)
                if self.k32.GetConsoleScreenBufferInfo(self.h, info):
                    self.orig_attr = int.from_bytes(info.raw[8:10], "little")
            except Exception:
                self.h = None

    def is_light_bg(self):
        bg = (self.orig_attr >> 4) & 0x0F
        return bg in (7, 8, 11, 14, 15)

    def cols(self):
        if self.is_win and self.h:
            try:
                info = ctypes.create_string_buffer(22)
                if self.k32.GetConsoleScreenBufferInfo(self.h, info):
                    buf_w = int.from_bytes(info.raw[0:2], "little")
                    if buf_w > 10:
                        return buf_w
            except Exception:
                pass
        try:
            return max(40, shutil.get_terminal_size((80, 25)).columns)
        except Exception:
            return 80

    def set_color(self, fg, bg=None):
        if not self.h:
            return
        if bg is None:
            bg = (self.orig_attr >> 4) & 0x0F
        attr = (bg << 4) | (fg & 0x0F)
        self.k32.SetConsoleTextAttribute(self.h, attr)

    def reset(self):
        if self.h:
            self.k32.SetConsoleTextAttribute(self.h, self.orig_attr)


CON = WinConsole()
IO_LOCK = threading.Lock()

if CON.is_light_bg():
    C_TITOLO = 1      # Blu scuro
    C_VERDE = 2       # Verde scuro
    C_ROSSO = 4       # Rosso scuro
    C_GIALLO = 6      # Ocra / Arancio scuro
    C_GRIGIO = 8      # Grigio antracite
    C_TESTO = 0       # Nero
    BARRA_FG = 15     # Bianco brillante
    BARRA_BG = 1      # Sfondo Blu scuro intenso
else:
    C_TITOLO = 11     # Ciano brillante
    C_VERDE = 10      # Verde lime
    C_ROSSO = 12      # Rosso chiaro
    C_GIALLO = 14     # Giallo brillante
    C_GRIGIO = 8      # Grigio
    C_TESTO = 7       # Bianco
    BARRA_FG = 0      # Nero
    BARRA_BG = 11     # Sfondo Ciano brillante


def _posiziona_finestra_alto_destra():
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        screen_w = int(user32.GetSystemMetrics(0))
        screen_h = int(user32.GetSystemMetrics(1))
        if screen_w <= 0 or screen_h <= 0:
            return

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            hwnd = kernel32.GetConsoleWindow()
        if not hwnd:
            return

        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        x = screen_w // 2
        y = 0
        w = screen_w // 2
        h = screen_h // 2
        user32.SetWindowPos(hwnd, 0, x, y, w, h, 0x0004 | 0x0010)
    except Exception:
        pass


def _risolvi_interprete():
    if shutil.which("py"):
        return ["py", "-3", "-u"]
    return [sys.executable or "python", "-u"]


def _chiudi_chrome_bot():
    if os.name != "nt":
        return
    try:
        cmd = (
            "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" -ErrorAction SilentlyContinue "
            "| Where-Object { $_.CommandLine -match '9222' -or $_.CommandLine -match 'dati_locali' } "
            "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        pass


atexit.register(_chiudi_chrome_bot)


def _pulisci_testo(txt):
    s = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", txt or "")
    s = re.sub(r"\[(?:0|1|22|30|31|32|33|34|35|36|37|90|91|92|93|94|95|96|97|107)m", "", s)
    s = re.sub(r"\[[0-9]+[GKJ]", "", s)
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s)
    return s.rstrip("\r\n")


def _formatta_durata(secondi):
    sec = max(0, int(secondi))
    mins, secs = divmod(sec, 60)
    return f"{mins:02d}:{secs:02d}"


def _stampa_colorata_unlocked(testo, fg=None, bg=None, end="\n"):
    if fg is not None:
        CON.set_color(fg, bg)
    sys.stdout.write(testo + end)
    sys.stdout.flush()
    CON.reset()


def _stampa_colorata(testo, fg=None, bg=None, end="\n"):
    with IO_LOCK:
        _stampa_colorata_unlocked(testo, fg=fg, bg=bg, end=end)


def _pulisci_riga_corrente_unlocked():
    w = max(20, CON.cols() - 1)
    CON.reset()
    sys.stdout.write("\r" + (" " * w) + "\r")
    sys.stdout.flush()


def _stampa_banner(titolo, bordo="="):
    linea = bordo * LARGHEZZA
    with IO_LOCK:
        print()
        _stampa_colorata_unlocked(linea, fg=C_TITOLO)
        _stampa_colorata_unlocked(f"{titolo:^{LARGHEZZA}}", fg=C_TITOLO)
        _stampa_colorata_unlocked(linea, fg=C_TITOLO)
        print()


def _stampa_riga_riepilogo(etichetta, valore, fg_valore=None):
    with IO_LOCK:
        _stampa_colorata_unlocked(f"  {etichetta:<22}", fg=C_TESTO, end="")
        _stampa_colorata_unlocked(str(valore), fg=fg_valore if fg_valore is not None else C_TESTO)


def _disegna_barra_unlocked(inizio, totale, completati):
    durata = _formatta_durata(time.time() - inizio)
    pct = int((completati / totale) * 100) if totale > 0 else 0
    blocchi_pieni = int((pct / 100) * 16)
    barra_vis = "=" * blocchi_pieni + "-" * (16 - blocchi_pieni)

    larg_barra = min(LARGHEZZA, max(40, CON.cols() - 2))
    testo_barra = f" TEMPO: {durata}  |  AVANZAMENTO: [{barra_vis}] {completati}/{totale} ({pct}%)"
    testo_padded = f"{testo_barra[:larg_barra]:<{larg_barra}}"

    _pulisci_riga_corrente_unlocked()
    _stampa_colorata_unlocked(testo_padded, fg=BARRA_FG, bg=BARRA_BG, end="")


def main():
    _posiziona_finestra_alto_destra()

    sep_sottile = "-" * LARGHEZZA
    _stampa_banner("MONITOR AUTOMAZIONE VINTED", bordo="=")

    if not TARGET_SCRIPT.exists():
        _stampa_colorata(f"[ERRORE] File non trovato -> {TARGET_SCRIPT}", fg=C_ROSSO)
        sys.exit(1)

    stato_shared = {
        "inizio": time.time(),
        "totale": 0,
        "completati": 0,
        "in_pausa": False,
        "attivo": True,
    }
    errori = []

    def _thread_barra():
        while stato_shared["attivo"]:
            time.sleep(1.0)
            if not stato_shared["attivo"] or stato_shared["in_pausa"]:
                continue
            with IO_LOCK:
                if stato_shared["attivo"] and not stato_shared["in_pausa"]:
                    _disegna_barra_unlocked(
                        stato_shared["inizio"],
                        stato_shared["totale"],
                        stato_shared["completati"],
                    )

    t_barra = threading.Thread(target=_thread_barra, daemon=True)
    t_barra.start()

    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"

    proc = subprocess.Popen(
        _risolvi_interprete() + [str(TARGET_SCRIPT)],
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

    codice = 0
    try:
        while True:
            riga = proc.stdout.readline()
            if riga == "" and proc.poll() is not None:
                break
            if not riga:
                time.sleep(0.15)
                continue

            pulita = _pulisci_testo(riga)
            if not pulita.strip():
                continue

            if "PAUSA LOGIN" in pulita:
                stato_shared["in_pausa"] = True
            elif "Sessione attiva confermata" in pulita:
                stato_shared["in_pausa"] = False

            m_tot = re.search(r"Scansione armadio completata:\s*(\d+)\s+annunci", pulita)
            if m_tot:
                stato_shared["totale"] = int(m_tot.group(1))

            m_f2 = re.search(r"Verifica\s+(\d+)/(\d+):", pulita)
            if m_f2:
                stato_shared["totale"] = int(m_f2.group(2))
                stato_shared["completati"] = max(stato_shared["completati"], int(m_f2.group(1)) - 1)

            if "RICARICATO E AGGIORNATO NEL DATABASE!" in pulita:
                tot_curr = stato_shared["totale"]
                comp_curr = stato_shared["completati"] + 1
                stato_shared["completati"] = min(tot_curr, comp_curr) if tot_curr > 0 else comp_curr

            is_nuova_fase = any(k in pulita for k in (
                "Verifico se la sessione",
                "Vado al tuo armadio",
                "Scansione armadio completata:"
            ))
            is_nuovo_art = bool(re.search(r"Verifica\s+\d+/\d+:", pulita))
            is_avvio_relist = ">>> AVVIO RICARICAMENTO" in pulita

            is_err = any(k in pulita for k in (
                "[ERRORE", "[AVVISO", "Avviso ", "Data caricamento non trovata",
                "Traceback", "ModuleNotFoundError", "RuntimeError",
                "ValueError", "FileNotFoundError", "SyntaxError", "IndentationError"
            ))
            is_ok = any(k in pulita for k in (
                "RICARICATO E AGGIORNATO",
                "cancellato con successo",
                "Sessione attiva confermata",
                "Nuovo annuncio pubblicato con successo",
                "COMPLETATA"
            ))
            is_warn = any(k in pulita for k in (
                "PAUSA LOGIN",
                "Categoria assente",
                "Rilevati messaggi/errori"
            ))

            if is_err:
                errori.append(f"[{datetime.now().strftime('%H:%M:%S')}] {pulita}")

            with IO_LOCK:
                _pulisci_riga_corrente_unlocked()

                if is_nuova_fase:
                    print()
                elif is_nuovo_art:
                    print()
                    _stampa_colorata_unlocked(sep_sottile, fg=C_GRIGIO)
                elif is_avvio_relist:
                    print()

                if is_err:
                    _stampa_colorata_unlocked(pulita, fg=C_ROSSO)
                elif is_ok:
                    _stampa_colorata_unlocked(pulita, fg=C_VERDE)
                elif is_warn or is_avvio_relist:
                    _stampa_colorata_unlocked(pulita, fg=C_GIALLO)
                elif "Attendo " in pulita:
                    _stampa_colorata_unlocked(pulita, fg=C_GRIGIO)
                elif is_nuovo_art:
                    _stampa_colorata_unlocked(pulita, fg=C_TITOLO)
                else:
                    _stampa_colorata_unlocked(pulita, fg=C_TESTO)

                if not stato_shared["in_pausa"]:
                    _disegna_barra_unlocked(
                        stato_shared["inizio"],
                        stato_shared["totale"],
                        stato_shared["completati"],
                    )
    except KeyboardInterrupt:
        codice = 130
    finally:
        stato_shared["attivo"] = False
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if proc.stdout:
            proc.stdout.close()
        try:
            atteso = proc.wait(timeout=5)
            if codice == 0:
                codice = atteso
        except Exception:
            pass
        _chiudi_chrome_bot()

    with IO_LOCK:
        _pulisci_riga_corrente_unlocked()

    durata_tot = _formatta_durata(time.time() - stato_shared["inizio"])
    tot_fin = stato_shared["totale"]
    comp_fin = stato_shared["completati"]
    pct_tot = int((comp_fin / tot_fin) * 100) if tot_fin > 0 else 0
    stato = "COMPLETATO CON SUCCESSO" if codice == 0 else f"INTERROTTO CON ERRORE (Codice: {codice})"

    _stampa_banner("RIEPILOGO ESECUZIONE", bordo="=")
    _stampa_riga_riepilogo("Durata totale:", durata_tot, fg_valore=C_TESTO)
    _stampa_riga_riepilogo("Annunci elaborati:", f"{comp_fin}/{tot_fin} ({pct_tot}%)", fg_valore=C_TESTO)
    _stampa_riga_riepilogo("Errori riscontrati:", len(errori), fg_valore=C_ROSSO if errori else C_VERDE)
    for err in errori:
        _stampa_colorata(f"    - {err}", fg=C_ROSSO)
    _stampa_riga_riepilogo("Stato finale:", stato, fg_valore=C_VERDE if codice == 0 else C_ROSSO)
    print()
    _stampa_colorata("=" * LARGHEZZA, fg=C_TITOLO)
    print()

    if codice != 0:
        sys.exit(codice)


if __name__ == "__main__":
    main()