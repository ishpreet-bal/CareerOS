# Saved job-board responses (synthetic)

Fictional responses in the exact shape the public Greenhouse, Lever and Ashby job-board
APIs return (ADR 0009). Used by tests and for offline demos:

```bash
careeros jobs discover --from-dir examples/boards --board greenhouse:examplarai:"Examplar AI" \
  --board lever:widgetdevices:"Widget Devices" --board ashby:quantumleaf:"QuantumLeaf"
```

File names are `<kind>-<slug>.json`. You can save a real board's JSON the same way and
import it without enabling network access.
