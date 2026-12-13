# Vinted Relist Bot

Bot in Python con Playwright per monitorare gli annunci del proprio armadio Vinted, salvare dati e foto in locale in percorsi portabili e ripubblicare automaticamente gli articoli oltre la soglia di giorni configurata.

## Struttura del progetto

- `vinted_relist.py`: motore principale di verifica sessione, scansione armadio, estrazione dati/foto, ripubblicazione ed eliminazione del vecchio annuncio.
- `monitor_vinted.py`: wrapper console con colori adattivi, pulizia caratteri di controllo, avanzamento in tempo reale e riepilogo finale.
- `avvia_vinted.bat`: lanciatore Windows in UTF-8 che supporta profili/quadranti, avvia il monitor e chiude i processi Chrome associati all'uscita.
- `config.example.json`: modello di configurazione da copiare in `config.json`.
- `requirements.txt`: dipendenze Python necessarie (`playwright`, `pillow`).
- `.gitignore`: esclude da Git configurazioni locali, cartella dati, cache e file temporanei.
- `config.json` *(locale, ignorato da Git)*: impostazioni personali dell'account e dei percorsi.
- `dati_locali/` *(locale, ignorato da Git)*: creata automaticamente per profili/cookie Chrome, database JSON e foto scaricate.

## Requisiti

- Windows 10 / Windows 11 con **Google Chrome** installato.
- **Python 3.10+** (`py` o `python`).

## Installazione

1. Clona o scarica il repository ed entra nella cartella del progetto:

```powershell
git clone <URL_DEL_REPOSITORY>
cd <CARTELLA_DEL_PROGETTO>