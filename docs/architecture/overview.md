# Architecture and service map

PIT Research Lab packages one local library. Its two active paths work separately:

1. **Reported data:** explicit local bytes → `data.twse.parse_snapshot` →
   `data.postgres.import_snapshot` → PostgreSQL rows and original byte custody.
   `data/native_v1.sql` is an explicit migration. Use `psql` or Psycopg to
   inspect claims, versions and occurrences.
2. **Synthetic science:** packaged synthetic dataset → `research.panel`
   → `pit.evaluation` and `domain` → `evaluation.walk_forward` →
   `evaluation.policy_comparison`. `environment` supplies the observation and
   decision boundary. The CLI exposes `pitlab synthetic` and `pitlab data`.

The storage path does not feed the synthetic panel. A future real-data adapter
will need separate evidence and qualified assertions. PostgreSQL stores exact
source bytes, never automatic admission. Keep those evidence records and their
rights context distinct from scratch analysis data. A separate scratch schema
can grant ordinary PostgreSQL create/update privileges when needed.

| Service | Actual interface and status |
| --- | --- |
| S01 Data Acquisition | **Partial.** `data.twse` validates bounded local OD-01/02 CSV bytes, including headers, source rows and version content. Synthetic fixtures verified. Provider acquisition and real file verification are pending. |
| S02 Data Management | **Verified on synthetic data.** `data.postgres` stores exact raw bytes, versioned values and source occurrences. Native transactions, role checks and backup/restore have physical tests. SQL and Psycopg can read the reported rows. |
| S03 PIT Information | **Verified synthetic kernels; real adapter pending.** `pit.evaluation` uses typed `domain` identity, evidence, temporal qualification, revision, and causal derivation logic. Stored native v1 rows remain unqualified. |
| S04 Research & Analytics | **Verified synthetic slice.** `research.panel` exposes per-cutoff revenue facts and a fixed dataset. `evaluation.walk_forward` fits and scores fixed folds. Research can continue directly in Python. |
| S05 Decision Environment | **Verified synthetic slice.** `environment.decisions` and `policies` share eligible observations and close all actions before evaluation marks. The historical four-cutoff example lives in `mvp.research_vslice`. |
| S06 Model & Agent | **Partial.** The fixed benchmark uses exact OLS and train-mean comparisons plus rule-based weekly policies. Arbitrary ML/DL/RL training and an agent orchestration runtime are outside the current library. |
| S07 Experiment & Evaluation | **Verified fixed protocol.** `evaluation` enforces maturity, purge, frozen predictions, exact ledger/costs, and replay checks on the packaged synthetic inputs. |
| S08 Research Workspace | **Partial.** Python, SQL, private local files and the offline F6 historical reader/rendering and synthetic projection. Integrated notebook UI, Agent Arena and live workspace services are pending. |

Historical F2 diagnostic adapters under `mvp/f2` and specialized source
profiles under `domain` verify original receipt contracts. Historical F5
closure and F6 replay formats use `mvp/f5` and `mvp/f6`. The old F5 writer
requires its original producer closure at the corresponding Git revision.
Files under `docs/mvp/v1.0` describe historical contracts and decisions.

- [Direct research and migration guide](../development/c03-b-research-api.md)
- [Native source storage, SQL and backup guide](../development/c03-c-native-data.md)
- [Historical evidence protocol](../protocols/pit-historical-evidence.md)
