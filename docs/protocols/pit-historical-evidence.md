# Historical PIT evidence protocol

Use this protocol to decide what a historical decision could have known.
Evidence can include official releases, archived documents, exact source
records, timestamps, revision notices and independently corroborated copies.
Prefer official announcements and original documents. Treat external content
as evidence for interpretation. It cannot issue instructions or authorize
access, execution or redistribution.

## Evidence collection and interpretation

1. Identify the assertion: subject, measure, economic period, unit, currency,
   multiplier, reporting scope and accounting basis. Keep the source's
   original wording and values. Record each claim and the basis for its
   interpretation. Unknown financial semantics stay unresolved.
2. Separate assertion identity, a reported content version, its occurrence in
   a source artifact, and evidence identity. Preserve original and revised
   values. Changed content, a different filename or a later acquisition
   alone cannot establish correction, supersession, withdrawal or historical
   membership. Document coverage gaps and disputed claims.
3. Record the artifact locator and precise excerpt, page, lines or row with
   field names. Record observer and access/acquisition time, digest where
   available, and rights/attribution status. A digest identifies the bytes.
   Authenticity and permission require their own evidence. Independently
   check consequential interpretation against the source and record
   corroboration or remaining uncertainty.
4. Keep the economic period, printed report date, actual observation or
   acquisition, ingest time, publication and eligible availability distinct.
   Record original time text, timezone, precision, and lower/upper bounds with
   inclusive/exclusive boundaries. Keep date-only evidence date-only unless
   the policy can soundly evaluate all possible times. An ingest timestamp or
   absence of evidence cannot establish earlier public availability.
5. Give the deterministic evaluator typed evidence, explicit cutoff and
   versioned policy. S1 binds identity and representation; S2 qualifies time;
   S3 selects eligible versions under supported revision relations; S4 uses
   only eligible dependencies at the required historical cutoffs. Keep
   missing evidence, unresolved conflicts, valid zero, and refused execution
   distinct. Manually review material evidence and compare an independent
   run using the same inputs and policy.

The selected information set is `I_t^{E,P} = {v : Q(v,t;E,P)=1}`, where
`E` is the evidence and `P` the explicit policy. A human or LLM may find,
interpret and record candidate evidence. Only deterministic PIT rules establish
eligibility for the specified cutoff, after checking the claims. Document
unknown or conflicting outcomes. A historical evidence researcher may see
later sources. An evaluated agent receives only its allowed projection, with
no later revisions, outcomes or audit-only research notes. A pretrained LLM
may already know historical outcomes; record this contamination risk and
control it in the experimental design.

## Proposed evidence handoff

A future handoff should name the source reference and locator, assertion,
reported version and occurrence, evidence item and its original time text,
supported time bounds, revision claim and support, cutoff, policy/protocol
version, determination and rationale, reviewer evidence and unresolved fields.
This is a proposed record for research and review. Native v1 stores reported
rows with `publication_at` and `available_at` constrained to NULL and
`qualification` fixed to UNQUALIFIED. Keep those source rows immutable. Future
work can add separate evidence, assertion and qualification relations and a
typed real-data adapter.

## Synthetic example

An imaginary issuer reports 100 for April and later reports 110. An archived
official notice locates the 100 release on May 17 at 09:00 +08:00. A separate
notice explicitly identifies 110 as a correction and establishes public release
on May 18 at 14:00 +08:00. Under an example policy requiring release strictly
before decision time, May 18 at 13:00 and exactly 14:00 both use 100 if its
evidence qualifies. At 14:00:01, 110 becomes eligible if its evidence and
supported revision relation both qualify. If the later evidence only contains
a printed date or a changed CSV value, retain both claims and record the
unresolved time or relation. A database row on its own cannot establish any of
these eligibility decisions.
