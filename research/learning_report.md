# Market Hunter — Historical signal learning report

- Generated UTC: 2026-12-05T18:37:39.851653+00:00
- Archived Hunter candidate rows: 187
- Matured candidate/horizon evaluations: 0
- Evaluations inserted/refreshed this run: 0

## Directional results

| Horizon | Direction | Total | Resolved | Correct | Wrong | No target | Ambiguous | Hit rate on resolved |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 10h | UP | 0 | 0 | 0 | 0 | 0 | 0 | n/a |
| 10h | DOWN | 0 | 0 | 0 | 0 | 0 | 0 | n/a |
| 20h | UP | 0 | 0 | 0 | 0 | 0 | 0 | n/a |
| 20h | DOWN | 0 | 0 | 0 | 0 | 0 | 0 | n/a |

## Score-band detail

### 10h UP

| Score band | Total | Correct | Wrong | No target | Ambiguous |
|---|---:|---:|---:|---:|---:|
| No matured samples | 0 | 0 | 0 | 0 | 0 |

### 10h DOWN

| Score band | Total | Correct | Wrong | No target | Ambiguous |
|---|---:|---:|---:|---:|---:|
| No matured samples | 0 | 0 | 0 | 0 | 0 |

### 20h UP

| Score band | Total | Correct | Wrong | No target | Ambiguous |
|---|---:|---:|---:|---:|---:|
| No matured samples | 0 | 0 | 0 | 0 | 0 |

### 20h DOWN

| Score band | Total | Correct | Wrong | No target | Ambiguous |
|---|---:|---:|---:|---:|---:|
| No matured samples | 0 | 0 | 0 | 0 | 0 |

## Interpretation and engine policy

- Hit rate is calculated only on resolved UP_FIRST/DOWN_FIRST outcomes.
- NO_TARGET and AMBIGUOUS_SAME_BAR are reported separately, not silently counted as losses or wins.
- Repeated and overlapping candidates can be correlated; sample counts are not independent trades.
- This report does not automatically alter the live Hunter engine. Any proposed rule change must be a separate version, tested chronologically out-of-sample, and reviewed before activation.
