# Vinted Relist Bot

Automazione in Python con Playwright per monitorare gli annunci del proprio armadio Vinted, salvare dati e foto in locale e ripubblicare automaticamente gli articoli che superano una soglia configurabile di giorni.

## Struttura del progetto

- `vinted_relist.py`: motore principale di verifica sessione, scansione armadio, lettura dati reali/foto, ripubblicazione ed eliminazione del vecchio annuncio.
- `monitor_vinted.py`: wrapper console posizionato in alto a destra con timer, barra di avanzamento, evidenziazione errori/avvisi e riepilogo finale.
- `avvia_vinted.bat`: lanciatore Windows in UTF-8 che avvia il monitor e chiude automaticamente la finestra di Chrome del bot al termine o alla chiusura della console.
- `config.example.json`: modello di configurazione da copiare in `config.json`.
- `requirements.txt`: dipendenze Python necessarie (`playwright`, `pillow`).
- `.gitignore`: esclude da Git configurazione personale, cartella dati locale e file temporanei/cache.
- `config.json` *(locale, ignorato da Git)*: impostazioni personali dell'account e dei percorsi.
- `dati_locali/` *(locale, ignorato da Git)*: creata automaticamente all'avvio per profilo/cookie Chrome, database JSON (`annunci_db.json`) e foto scaricate.

## Funzionalità principali

- **Controllo sessione su profilo**: verifica il login direttamente sull'URL dell'armadio e mette in pausa l'esecuzione se è necessario effettuare l'accesso manuale.
- **Data reale ed età dettagliata**: estrae la data effettiva di caricamento dai dati dell'annuncio e calcola l'età in **giorni, ore e minuti**.
- **Gestione rigorosa degli avvisi**: se un articolo presenta dati incompleti o generi un avviso (es. data di caricamento non rilevabile), il bot interrompe l'elaborazione su quell'articolo senza alterare il database, lo registra come errore e passa al successivo.
- **Monitoraggio e pulizia automatica**: finestra dedicata con barra di avanzamento in tempo reale, riepilogo finale (durata, annunci elaborati, errori riscontrati) e chiusura automatica del browser dedicato alla chiusura del `.bat`.

## Requisiti

- Windows 10 / Windows 11 con **Google Chrome** installato.
- **Python 3.10+** (con launcher `py` o `python` disponibile).

## Installazione

1. Clona o scarica il repository in una cartella locale.
2. Apri un terminale nella cartella del progetto ed esegui:

```powershell
py -m pip install -r requirements.txt
py -m playwright install chromium