# C03-A infrastructure retirement

This note records the C03-A checkpoint. See the [current research API](c03-b-research-api.md) for direct Python calls and CLI usage.

The package remains `pit_research_lab` and the distribution remains
`pit-research-lab`. The `pitlab` command shows package help and version.

## Removed interfaces

- `pit_research_lab.mvp.f6.backend` and the F6 launcher and harness under
  `platform_probes/mvp_f6/` are retired. The F6 submission, run receipt, run
  status and error transport records are no longer accepted by the view parser.
- `pit_research_lab.mvp.f2.resource_access`, `resource_binding`,
  `resource_bodies` and `resource_contracts` are retired, along with the
  candidate `pit_research_lab.mvp.if03` package. A draft reference conveys
  no source access, PIT qualification or export authorization.
- The removed paths and exact bytes are in Git at
  `008152b512149c5eccb7e0e352201e25addf4f11`. External imports of these
  modules and transport records need to be removed or migrated.

## Entry points at the C03-A checkpoint

- Synthetic PIT selection and projection remain in `pit_research_lab.domain`
  and the active F2 adapters. Existing source, representation and observation
  checks still apply.
- Use `python -m pit_research_lab.mvp.research_vslice.cli --output-dir …` or
  `python -m pit_research_lab.mvp.f3_l1.cli --output-dir …` with an activated
  project environment and a fresh absolute target directory outside the
  checkout. The existing F5 embedding API still requires the injected
  `OriginWitness` described in `pit_research_lab.mvp.f5.cli`.
- The F6 synthetic projection and read-only result contracts remain available.
  Use the [offline historical F5 viewer](../mvp/v1.0/f6-historical-f5-view-v1.0.md)
  with its authorized private archive. Repository fixture tests exercise the
  viewer without that archive.
- Keep using the guarded PostgreSQL route documented at that checkpoint and the documented
  [test commands](testing.md). The hosted runner still requires the F4-D1 test
  and checks that every selected PostgreSQL test reports all phases.

The direct F3-to-F5 handoff, database tooling and TWSE import are later work.
