# genome_note_submission

This workflow prepares batches of genome notes for submission to
[Wellcome Open Research](https://wellcomeopenresearch.org/) (WOR).
It checks public accessions and benchmarks reported genome assembly metrics
against Earth BioGenome Project (EBP) quality standards. It generates JATS XML
and validates each submission package before upload through the journal API.

Each note has two main inputs. The **edited Markdown manuscript** supplies
the article text, tables and author information. The **context JSON** from
`genome_note_builder` supplies the accession identifiers and assembly metrics.
Pandoc also produces PDF and Word copies for review from the same manuscript.

[Prepare a batch](#prepare-a-batch) · [Assembly benchmarking](#assembly-benchmarking) · [Submit a batch](#submit-a-batch) · [Export one note](#export-one-note) · [Implementation and tests](#implementation-and-tests)

## What the workflow checks

| Function | Implementation |
| --- | --- |
| Data availability | Checks that ENA studies, reads and assemblies are public, with an NCBI fallback for assembly verification. |
| Genome assembly benchmarking | Checks the three-part EBP assembly metric, BUSCO completeness and *k*-mer completeness against the thresholds for the assembly being assessed. |
| Document validation | Checks each article offline against the NLM JATS Publishing 1.2 DTD (MathML 2). |
| Publisher-specific validation | Versioned Wellcome Open Research genome notes importer rules. |
| Submission validation | Checks of authorship, affiliations, funding statements, figures and submission packages. |
| Regression testing | Tests for publisher-specific rules and document post-processing. |
| Submission tracking | API receipts, batch reports, duplicate submission prevention and safe retries. |

**Scientific standards in this workflow apply to genome assembly benchmarking.**
The workflow checks the article XML against the JATS schema and applies the WOR
importer rules to the XML and submission package. For example, a note can have
valid JATS XML even if the combined *k*-mer completeness needed to benchmark
its phased assembly is missing. A missing affiliation city can also cause a
note to fail the WOR checks even when its assembly meets every benchmark.

## Prepare a batch

Run the commands from the repository root. For a first run, install the
dependencies, set up local DTD validation and prepare the batch folder below.

### Dependencies

- Python 3.11 or later for the batch workflow (which imports `tomllib`)
- [Pandoc](https://pandoc.org/) 3.x
- [pandoc-crossref](https://github.com/lierdakil/pandoc-crossref)
- [panflute](https://github.com/sergiocorreia/panflute) (`pip install panflute`)
- `xmllint` (libxml2) for [local DTD validation](#local-dtd-validation)
- XeLaTeX (for PDF output)
- `gspread` and a Google service account for live tracker updates

### First run

Dry runs are useful for checking whether the genome note can be submitted via this route.

```bash
# Install the pinned NLM JATS Publishing 1.2 DTD
bin/gn-setup-dtd

# Prepare and check every note without submitting to the journal
bin/gn-batch /path/to/my_batch
```

The dry run makes network requests to check public accessions. It generates
the benchmarking evidence (`<ToLID>.benchmarking.json`), article XML, validation reports and ZIP packages
locally. Review `_wor_output/batch_results.csv` and the files for each ToLID.
If any note fails preparation or validation, the workflow stops before
uploading any notes. Correct the inputs and repeat the dry run.

### Batch folder layout

Use one subfolder per genome note. All notes in a batch must belong to the
same WOR gateway area. Include the manuscript, context JSON, bibliography
and figure files for each note.

```text
my_batch/
  wor-batch.toml
  Acompsia_subpunctella/
    ilAcoSubp1.md
    PRJEB96678_context.json
    intro.bib
    Fig_1.gif
    Fig_1.tif
    ...
  Another_species/
    xxAnoSpec1.md
    PRJEB12345_context.json
    ...
```

Every batch must contain `wor-batch.toml`, copied from
[`examples/wor-batch.toml`](examples/wor-batch.toml). It explicitly identifies the WOR gateway area for
manual production routing:

```toml
[submission]
gateway_area = "Project Psyche"
```

Keep one gateway area per batch. The generated JATS retains
`gateway=treeoflife` and adds the comment e.g. `<!-- Gateway area: Project Psyche -->` beside that metadata for internal use by the journal. Generation fails if the batch setting is absent, empty, unsafe for an XML comment, or missing from the final JATS.

### Authors and affiliations

As a local pre-submission source requirement, every personal contributor in
the Markdown `author:` and `last-author:` metadata must have a non-empty,
plausible email address. Addresses containing spaces or line breaks are
rejected. Add `- collab: Collective Name` to the ordered `author:` list to place a
collective at a specific point in the byline. The top-level `collab:` list follows
`author:`. A collective in either location requires an email only when designated
as corresponding. `gn-batch` applies this check in dry runs before JATS conversion and ZIP
packaging; it is separate from the unchanged shared submitter email configured
for WOR authentication.

For WOR acceptance, at least one author must be designated as a corresponding author.
Use the quoted string
`corresp: 'yes'` on that author's entry, alongside their email:

```yaml
last-author:
  - given-names: Jane
    surname: Doe
    email: jd36@institution.ac.uk
    corresp: 'yes'
```

A collective corresponding author is also accepted:

```yaml
collab:
  - name: Genome Sequencing Consortium
    email: collective@example.org
    corresp: 'yes'
```

For entries in the top-level `collab:` list, unquoted YAML `corresp: yes` /
`no` (booleans) are also accepted and normalised to JATS `yes` / `no`.

Multiple corresponding authors are allowed. Each must have a non-empty personal
or collective name and a plausible email. An email alone or the shared API
submitter does not satisfy the requirement. Omit `corresp` for other authors or
use `corresp: 'no'`; other values are rejected. `gn-batch` stops before public
accession checks or packaging when this source requirement fails. The profile
also accepts either a personal or collective main-article author with
`corresp="yes"` and a plausible direct email in the generated XML.

Set a nonblank `city:` in every entry in the manuscript's `affiliation:` metadata.
Profile 1.4.8 permits a collective-only byline with no affiliations and requires
a populated `<city>` for every affiliation supplied.

### Figure files

For WOR submission, each figure must have both a GIF and a matching TIFF in its note folder (for
example, `Fig_1.gif` and `Fig_1.tif`). The JATS references the GIF, while the
flat submission ZIP contains both files. Packaging fails before submission if
either member of a figure pair is missing; alternate PNG and SVG files are not
included.

## Assembly benchmarking

Howe et al. (2026) describe the EBP targets for contiguity, base accuracy and
completeness in *Generating eukaryotic reference genome assemblies: Earth
BioGenome Project quality standards and recommendations*. [arXiv preprint 2610.03075](https://doi.org/10.48550/arXiv.2610.03075)

The rules below describe how this workflow selects the applicable assembly
benchmark and evaluates BUSCO and *k*-mer completeness using the metrics in
the context JSON. The benchmarking JSON records the selected standard and why
it applies.

### Assembly metrics and public accessions

For every note, the script checks that the ENA study, raw reads and assemblies
are public; verifies the reported EBP metric against the built-in `6.C.Q40` standard;
requires the reported *k*-mer completeness to exceed 90%; and applies the BUSCO
threshold only to the assembly proposed as the reference genome. For two or
more haplotype assemblies, the *k*-mer check requires
`combined_kmer_completeness`; it never substitutes either haplotype's
individual value. Single and haploid assemblies use their reported primary
assembly value. This gate is identical for plants and other taxa.
If an ENA assembly lookup errors, the script can verify the same accession and
version through NCBI Datasets.

### EBP standards and ultra-low-input (ULI) sequencing

The workflow selects the benchmark and records saved `ebp_reference_standard`
values and `ebp_standard` overrides as ignored inputs. Bryophyta,
Marchantiophyta and Anthocerotophyta use `5.C.Q40` whenever the PacBio metadata
document ULI sequencing. This selection is independent of
the observed EBP metric. For other taxa, the workflow selects `5.C.Q40` only
when contig continuity is the failing EBP component and both ULI sequencing
and a linked, positive DNA extraction yield **strictly below 100 ng** are
documented. Exactly 100 ng does not qualify for this exception. All other
benchmarking checks apply.

For the yield-based exception, the supported field is
`extraction_container_yield_ng`, either at the context level or within
`pacbio_library_workflows`. It must have an
`extraction_uid` or `extraction_name` matching the PacBio extraction links
(`pacbio_portal_extraction_*`, the `portal_extraction_*` values in
`seq_data.PacBio`, and any per-library workflows). Every available PacBio
extraction link must match; missing links, conflicting values, multiple
extraction identities or containers, and unresolved per-library review warnings
block the exception. Duplicate measurements for the same extraction are not
summed. Valid numbers may be comma-grouped and are interpreted in ng; unknown,
zero, negative, non-finite or ambiguously formatted values are rejected.

Generic `dna_yield_ng` is not a fallback: depending on its source it can be a
post-shearing QC value. RNA yield, concentration and a selected library-input
amount also cannot establish the exception. ULI must be present in explicit
PacBio protocol or pipeline metadata; a saved `ebp_reference_standard_reason`
of `uli` is insufficient. This is a conservative local rule using linked
extraction yield as evidence; it does not prove the maximum biological DNA
availability of the species. See [EBP standards, section 1(2)](https://www.earthbiogenome.org/report-on-assembly-standards).

When the yield-based exception is needed, missing yield evidence blocks
automated submission. Supply the supported extraction metadata only when its
provenance is established.
The evidence JSON records the policy version, default and selected benchmarks,
ULI metadata, yield source and extraction identifiers, and the decision reason.
Metric failures also produce evidence JSON before any network validation or
package generation. A passing report identifies `5.C.Q40` as the reference
standard for ultra-low input sequencing. The decision evidence records the
eligibility details.

### BUSCO assessment of the reference assembly

All Plantae, including mosses, liverworts and hornworts, use total BUSCO
completeness (`C > 90%`) by default. Other taxa use `S > 90%`. Plantae is
recognised from `kingdom_taxid` 33090. A missing or non-numeric kingdom taxid
stops generation. Mosses and liverworts require `viridiplantae_odb12` for the
proposed reference assembly. The workflow identifies these divisions from the
NCBI lineage or the context's `bryophyte_division` field. Hornworts use their
selected lineage dataset.

For a phased assembly, the reference is resolved by matching
`assembly_name` to exactly one haplotype assembly name; generation stops if
the mapping is absent or ambiguous.
BUSCO `C`, `S`, and `D` are all reported, but `D` has no independent pass/fail
threshold. The other haplotype's BUSCO result does not affect the decision.
For all taxa, the BUSCO paragraph and JSON evidence also report the lineage
dataset (including its OrthoDB release) and BUSCO software version recorded in
the context JSON for the reference assembly. Missing optional provenance is
printed as `not reported`. When overriding BUSCO scores with
`[[benchmarking.busco]]`, provide the `lineage` and `version` for that assessment.
The same required lineage applies to moss and liverwort score overrides.

### Reporting the assessment

The EBP sentence is assembly-aware: phased records say `Haplotype 1`, while
unphased primary/alternate records say `The primary assembly`.
Its Q component continues to use the reference assembly's QV (haplotype 1 for
the current phased notes, or the primary assembly). The *k*-mer gate uses the
combined Merqury value when multiple haplotype assemblies are reported.

The agreed reviewer wording is kept in the editable
[`templates/automated_benchmarking.xml`](templates/automated_benchmarking.xml) file.

## Submit a batch

**The following command submits to the live WOR API.** Run it only after
reviewing the dry run results for the whole batch.

```bash
export GOOGLE_SERVICE_ACCOUNT_JSON='/path/to/google-service-account.json'
bin/gn-batch /path/to/my_batch --submit
```

If `WOR_API_PASSWORD` is not already set, `gn-batch` asks twice for the normal
WOR login password in the Terminal with input hidden and proceeds only when the
entries match. The workflow constructs the base64-encoded
authorization value without storing the password.
The authorization header is built in memory from
`tol-genome-note@sanger.ac.uk` and `WOR_API_PASSWORD`.
The live endpoint and shared submitter/authentication email are visible in
`config/batch.toml`.

Immediately before every upload, including `--resubmit`, the workflow revalidates
the current XML and ZIP and checks that the packaged XML matches. A previously
passing report cannot bypass these checks.

### Results and safe retries

Generated material is written under `my_batch/_wor_output/<ToLID>/`, including
the rendered benchmarking XML and JSON evidence, final JATS, flat submission
ZIP, profile report, DTD report, logs and immutable API receipts. A concise
`my_batch/_wor_output/batch_results.csv` summarises the batch.

Each API attempt, including its gateway area, is also appended to the `WOR API submissions` tab in the ToL genome note editor’s master tracker and records spreadsheet.
If that write fails after an accepted API response, the local receipt remains;
re-running the same command synchronises the receipt without resubmitting the
package. A changed package with a previous accepted receipt is blocked unless
`--resubmit` is given explicitly.

## Export one note

The PDF, DOCX and JATS export commands take a Markdown file as their first
argument. If you omit the output path, the export commands derive the filename from the input. The validation command takes an existing XML file and optionally
the final ZIP. For a full production run, use `bin/gn-batch`.

```bash
# PDF via XeLaTeX
bin/gn-pdf ilActPoly1.md

# DOCX for review (figures and tables inline)
bin/gn-docx-review ilActPoly1.md

# DOCX for submission (figures and tables at end)
bin/gn-docx-sub ilActPoly1.md

# JATS XML for Wellcome Open Research (after benchmarking has been rendered)
bin/gn-jats ilActPoly1.md ilActPoly1.xml ilActPoly1.benchmarking.xml "Darwin Tree of Life"

# Re-run the importer-profile preflight, optionally against the final ZIP
bin/gn-jats-validate ilActPoly1.xml
bin/gn-jats-validate ilActPoly1.xml Species_name.zip --json-out preflight.json
```

## Manuscript preparation

### Grant statements

Supply the full grant narrative in the Markdown `funding_statement` metadata,
including every award listed under `funder`. Following the publisher's
`NewTemplate.xml`, the JATS template emits a plain-text `<funding-statement>`
for that narrative, followed by a separate `<funding-statement><italic>...`
for the standard funder-role sentence. The publisher explicitly says not to
append the role sentence to the grant narrative. Keep the italic wrapper on
the separate role sentence; removing it preceded the November import errors.

Profile 1.4.6 rejects missing or empty grant narratives, combined grant and role
statements, a plain or misplaced separate role sentence, duplicate grant
narratives, and structured award IDs absent from the narrative. The role sentence
is optional when inapplicable, as stated in the publisher's example. These
checks also run immediately before upload. Previously submitted XML, ZIPs and
receipts remain historical evidence; a correction requires the journal's
production process rather than another new-article API submission.

### Figure-caption authoring

Mark the short, main part of every figure caption with a leading bold span:

```markdown
![**Hi-C contact map of the *Species name* genome assembly**. Assembled chromosomes are shown in order of size.](Fig_3_Pretext.gif){#fig:Fig_3_Pretext}
```

This single marker serves both outputs: it makes the main caption bold in the
local PDF/DOCX and tells the JATS filter to generate:

```xml
<caption><title>Hi-C contact map of the <italic>Species name</italic> genome assembly.</title><p>Assembled chromosomes are shown in order of size.</p></caption>
```

The filter deliberately removes `<bold>` from the JATS `<title>` because the
journal styles the title automatically. Put the delimiter immediately after
the closing `**`; a delimiter already inside the marker is also accepted. For
a title-only caption, make the whole caption bold. A bold span later in the
explanatory prose is not treated as the title marker.

Older unmarked multi-sentence captions remain convertible: the post-processor
uses its safe first-sentence fallback and prints a warning naming the figure.
Correct the Markdown marker before preparing a new submission batch rather
than relying on that fallback.

Do not put bibliography citations such as `[@smith2020]` inside figure or table
captions. Figures/tables become raw JATS before the outer cite processor runs,
so the filter stops with a named error instead of allowing an unresolved
citation into a submission. Put the citation in adjacent body text.

### Table identifiers

Use semantic source identifiers such as `{#tbl:assembly-statistics}` and
`[@tbl:assembly-statistics]`. The JATS filter assigns `T1`, `T2`, and so on in
document order and makes each `<xref>` point to that generated
`<table-wrap>`. Optional tables can therefore be inserted or omitted without
changing the semantic target of later references.

Legacy identifiers matching `tbl:tableN` still convert, but the filter emits a
migration warning. This is deliberately non-fatal for completed genome notes;
new templates and fixtures must use semantic IDs.

## Implementation and tests

### Repository layout

```text
bin/          command-line entry points, including gn-batch
workflow/     batch preparation, benchmarking, submission and tracking
config/       workflow settings, including batch.toml
examples/     sample batch configuration
filters/      Lua and Python Pandoc filters
profiles/     versioned journal/importer contracts and rule provenance
templates/    LaTeX template, JATS-XML template, DOCX reference doc, CSL, fonts
tests/        regression fixtures for publisher-specific rules
validators/   executable profile-aware preflight checks
```

### Filter order

All four export wrappers first apply `strip_sample_editorial_comments.lua`.
HTML comments headed `Additional sample and collection information` remain in
the source Markdown for editorial review and are removed before PDF, DOCX or
submission XML conversion. The source manuscript is not modified.

The filters must be applied in the given order to render correct JATS-XML.

**JATS pipeline:**
1. `normalize_pandoc_inputs.lua` — rewrites BibTeX italic markers; promotes table IDs
2. `pandoc-crossref` — resolves `@fig:` / `@tbl:` cross-references
3. `fix-figtbl-xref.py` — converts figure/table elements to raw JATS blocks and
   maps semantic Markdown table IDs to document-order JATS targets, and maps
   the leading bold caption marker to `<title>` plus explanatory `<p>`
4. `--citeproc` — processes citations using BibTeX input and CSL
5. JATS writer using Pandoc and an XML template
6. `postprocess-jats.py` — sorts and styles references, limits displayed author
   lists to three plus `<etal/>`, retains a warning-producing legacy caption
   fallback, and normalises unsafe spacing
7. `gn-jats-validate` — enforces the versioned Wellcome genome notes importer
   profile; `gn-jats` stops with a non-zero status if this preflight fails.

The current publisher-specific contract is
[`profiles/wellcome-genome-notes/1.4.8.json`](profiles/wellcome-genome-notes/1.4.8.json). Its provenance and human-readable
rule register are in [`profiles/wellcome-genome-notes/RULES.md`](profiles/wellcome-genome-notes/RULES.md). This profile is
an additional check and does not replace ordinary JATS DTD validation.

`bin/gn-jats` always uses the tracked canonical template at
`templates/tol_jats_publishing.xml`. The old
`~/genome_note_templates/tol_jats_publishing.xml` path is only a compatibility
symlink for historical commands; it is not a second editable template.

**DOCX submission pipeline:**
1. `inject_frontmatter.lua` — injects styled author/affiliation/grant block
2. `pandoc-crossref`
3. `extract_figs_tables.lua` — moves figures and tables after references
4. `--citeproc`

**DOCX review pipeline:** same as submission but without `extract_figs_tables.lua`.

**PDF pipeline:** `pandoc-crossref` → `--citeproc` → XeLaTeX.

### Regression tests

Run the profile and post-processor regression tests from the repository root.

```bash
python3 -m unittest discover -v
```

### Local DTD validation

With Python 3.11 or later and `xmllint` on your path, run the installer from
the repository root before the first batch.

```bash
bin/gn-setup-dtd
```

The installer downloads the JATS Publishing 1.2 DTD (MathML 2) directly from
the US National Library of Medicine (NLM). It verifies the archive's pinned
SHA-256 checksum, installs the schema in `.deps/jats-publishing-1.2/` and writes
a local XML catalog. Rerun the same command to check an installation offline
or download a fresh copy if files are missing or damaged. [NLM schema distribution](https://public.nlm.nih.gov/projects/jats/publishing/1.2/)

In both dry runs and live submissions, `gn-batch` verifies the installed schema
before benchmarking. For each article it resolves the DOCTYPE through the
local XML catalog and runs `xmllint --nonet --noout --valid` offline. An
unsupported DOCTYPE or an internal DTD subset fails validation. Accession
lookups, journal uploads and tracker updates use network connections.

The WOR importer profile checks the XML and ZIP against the journal's rules.
For an optional audit of JATS4R tagging recommendations, run the Docker
validator separately. [JATS4R Docker validator](https://github.com/JATS4R/jats-validator-docker)

Each `*.dtd-validation.json` records the local validator's exit status,
diagnostics, XML checksum, NLM archive URL and checksum, and DTD-file checksums.
Validation errors block submission. API receipts record the response status
and IDs and omit authentication headers and passwords.

#### Schema directory and upgrades

To choose a schema directory, set `dtd_directory` under `[validation]` in
`config/batch.toml`. Relative paths start at the repository root. If you use a
different configuration file, pass `--config /path/to/batch.toml` to both
`bin/gn-setup-dtd` and `bin/gn-batch`.

If you used the previous default JATS4R checkout, run `bin/gn-setup-dtd` once
to install the standalone copy. Until then, batches can validate XML against
the existing schema. A custom `jats4r_directory` still selects its
`jats/src/niso-jats/publishing/1.2` subdirectory unless you set `dtd_directory`.


### References for genome assembly benchmarking

- Earth BioGenome Project (2026). [Report on Assembly Standards, version 7][ebp-v7].
- Howe et al. (2026), arXiv preprint. [Generating eukaryotic reference genome assemblies: Earth BioGenome Project quality standards and recommendations][howe-ebp].
- Alam et al. (2025), *BMC Biology*. [Universal orthologs infer deep phylogenies and improve genome quality assessments][alam-busco].
- Zhou et al. (2026), *Journal of Genetics and Genomics*. [Universal single-copy ortholog benchmark gene set for bryophytes][zhou-bryophytes].

[ebp-v7]: https://www.earthbiogenome.org/report-on-assembly-standards "EBP Report on Assembly Standards, version 7"
[howe-ebp]: https://arxiv.org/abs/2610.03075v1 "Generating eukaryotic reference genome assemblies: Earth BioGenome Project quality standards and recommendations"
[alam-busco]: https://doi.org/10.1186/s12915-025-02328-2 "Universal orthologs infer deep phylogenies and improve genome quality assessments"
[zhou-bryophytes]: https://doi.org/10.1016/j.jgg.2025.07.009 "Universal single-copy ortholog benchmark gene set for bryophytes"