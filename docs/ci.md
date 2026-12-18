# CI

Bei jedem Push und jedem Pull Request laufen vier kurze Jobs. Sie bleiben offline: kein Europe PMC, kein UniProt, kein LLM.

| Job | Was er prüft |
| --- | --- |
| `agentsync` | Die Offline-Tests von agentsync |
| `syntax` | Ob die Python-Dateien kompilieren |
| `data_gathering` | Tabelle laden, Suche, Volltext, Cache, Paper-Ablage |
| `product` | Alle Tests unter `tests/` |

Die Datenerfassung wird mit den vorhandenen Tests und gespeicherten Antworten geprüft. Ein Test, der doch ins Netz geht, scheitert sofort. Ein fehlendes Modul überspringt den Job, damit ein Teilbranch nicht an fremdem Code hängt.

Lokal, aus dem Repo-Root:

```
bash .github/scripts/run-tests.sh agentsync
bash .github/scripts/run-tests.sh syntax
bash .github/scripts/run-tests.sh gathering
bash .github/scripts/run-tests.sh product
```

Die private Tracertabelle liegt nicht im Repo. Ein Test, der `data/input/10_diseases_expanded.csv` braucht, schlägt in der CI fehl. Solche Tests brauchen eine kleine Fixture im Test selbst.
