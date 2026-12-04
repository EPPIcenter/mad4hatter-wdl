#!/usr/bin/env python3
"""Upsert QC results onto the Terra tables for one sequencing run.

Per-sample metrics go to ``library_sample`` (or ``--entity-type``). Flagged
negative-control and polyclonal targets become ``control_hit`` rows. The HTML
report link and the per-batch summary go to ``sequencing_run``.

``run_decision``, ``reviewer``, and ``notes`` are never written. Specimen
status is not updated.
"""

from __future__ import annotations

import argparse
import glob
import os
import re
from urllib.parse import quote

# Worst-status wins when a sample has multiple reactions with different statuses.
STATUS_RANK: dict[str, int] = {"reprep": 0, "repool": 1, "pass": 2}

ManifestInfo = dict[str, str]

# Kept in sync with ampseqQC::read_manifest(). Unlike R's read.csv, this CSV
# reader has no na.strings conversion, so a literal "NA" stays the string "NA"
# here rather than becoming a missing value.
VALID_SAMPLE_TYPES: set[str] = {"positive", "negative", "sample", "NA"}

# Kept in sync with ampseqQC::standardise_illumina_sample_name(): only strips a
# trailing sequencer suffix (optionally with a lane suffix) when one is
# actually present, so a manifest using the bare QC sample name is unaffected.
SEQUENCER_SUFFIX = re.compile(r"_S\d+(_L\d+)?$")

# A person sets these on sequencing_run after reading the report. QC must not.
UNTOUCHED_RUN_COLUMNS = ("run_decision", "reviewer", "notes")

CONTROL_HIT_ENTITY = "control_hit"
SEQUENCING_RUN_ENTITY = "sequencing_run"
SAMPLE_NAME_ATTRIBUTES = ("library_sample_name", "Library_sample_name", "sample_name")
RUN_ATTRIBUTES = ("sequencing_run_id", "sequencing_run")


def read_rows(file_path: str, delimiter: str) -> list[dict[str, str]]:
    from ops_utils.csv_util import Csv

    if os.path.getsize(file_path) == 0:
        return []
    return Csv(file_path=file_path, delimiter=delimiter).create_list_of_dicts_from_tsv() or []


def attribute_text(value: object) -> str:
    """Flatten a Terra attribute that may be a string or an entity reference."""
    if isinstance(value, dict):
        for key in ("entityName", "entity_name", "name"):
            if value.get(key):
                return str(value[key])
        return ""
    if value is None:
        return ""
    return str(value)


def entity_reference(entity_type: str, entity_name: str) -> dict[str, str]:
    return {"entityType": entity_type, "entityName": entity_name}


def _entity_matches_sample(entity: dict, sample_name: str) -> bool:
    name = str(entity.get("name", ""))
    suffix = name[len(sample_name):] if name.startswith(sample_name) else ""
    if name == sample_name or SEQUENCER_SUFFIX.fullmatch(suffix):
        return True
    attributes = entity.get("attributes") or {}
    return any(attribute_text(attributes.get(key)) == sample_name for key in SAMPLE_NAME_ATTRIBUTES)


def _entity_matches_run(entity: dict, sequencing_run_id: str) -> bool:
    if not sequencing_run_id:
        return False
    name = str(entity.get("name", ""))
    if name.startswith(sequencing_run_id + "_") or name.startswith(sequencing_run_id + "-"):
        return True
    attributes = entity.get("attributes") or {}
    return any(attribute_text(attributes.get(key)) == sequencing_run_id for key in RUN_ATTRIBUTES)


def _composed_ids(sequencing_run_id: str, sample_name: str) -> set[str]:
    if not sequencing_run_id:
        return set()
    return {
        f"{sequencing_run_id}_{sample_name}",
        f"{sequencing_run_id}-{sample_name}",
        f"{sequencing_run_id}__{sample_name}",
    }


def resolve_terra_ids(
    sample_names: set[str],
    entities: list[dict],
    sequencing_run_id: str = "",
) -> dict[str, str]:
    """QC sample_name -> the library_sample id already in the Terra table.

    Library-sample ids include the sequencing run id plus the manifest sample
    name (``{run}_{sample}``, with ``-`` or ``__`` also accepted). A row is
    also matched when its attributes name that sample and that run. Names with
    no match, or more than one, are left out rather than guessed at.

    Without a sequencing run id, matching falls back to an exact id or an id
    that is the sample name plus a sequencer suffix. That fallback is not used
    once the run id is known, so a launch cannot attach this run's metrics to
    a different prep of the same sample name.
    """
    resolved: dict[str, str] = {}
    for name in sorted(sample_names):
        sample_matches = [entity for entity in entities if _entity_matches_sample(entity, name)]
        if sequencing_run_id:
            composed = _composed_ids(sequencing_run_id, name)
            chosen = [
                entity
                for entity in sample_matches
                if _entity_matches_run(entity, sequencing_run_id) or entity.get("name") in composed
            ]
            chosen.extend(entity for entity in entities if entity.get("name") in composed and entity not in chosen)
        else:
            chosen = sample_matches

        matches = sorted({str(entity.get("name", "")) for entity in chosen if entity.get("name")})
        if len(matches) == 1:
            resolved[name] = matches[0]
        elif matches:
            print(f"WARNING: '{name}' matches multiple Terra ids ({', '.join(matches)}); skipping.")
        else:
            print(f"WARNING: no Terra id found for '{name}'; skipping.")
    return resolved


def worst_status_by_sample_name(summary_csv_path: str) -> dict[str, str]:
    """sample_name -> worst status ('reprep' > 'repool' > 'pass') across its reactions."""
    per_sample: dict[str, str] = {}
    for row in read_rows(summary_csv_path, delimiter=","):
        sample_name = row["sample_name"]
        status = row["status"]
        if sample_name not in per_sample or STATUS_RANK.get(status, 99) < STATUS_RANK.get(per_sample[sample_name], 99):
            per_sample[sample_name] = status
    return per_sample


def summarize_qc_status(summary_csv_path: str, terra_id_by_name: dict[str, str]) -> dict[str, str]:
    """Terra sample id -> worst status ('reprep' > 'repool' > 'pass') across its reactions.

    sample_names with no entry in terra_id_by_name are dropped.
    """
    per_sample: dict[str, str] = {}
    for sample_name, status in worst_status_by_sample_name(summary_csv_path).items():
        terra_id = terra_id_by_name.get(sample_name)
        if terra_id is None:
            continue
        per_sample[terra_id] = status
    return per_sample


def summarize_mean_prop_good_loci(summary_csv_path: str, terra_id_by_name: dict[str, str]) -> dict[str, float]:
    """Terra sample id -> mean of prop_good_loci across all of its reactions (there may be more than two).

    Rows whose sample_name has no entry in terra_id_by_name are dropped.
    """
    values_by_sample: dict[str, list[float]] = {}
    for row in read_rows(summary_csv_path, delimiter=","):
        sample_name = terra_id_by_name.get(row["sample_name"])
        if sample_name is None:
            continue
        values_by_sample.setdefault(sample_name, []).append(float(row["prop_good_loci"]))
    return {sample_name: sum(values) / len(values) for sample_name, values in values_by_sample.items()}


def read_manifest(manifest_path: str) -> dict[str, ManifestInfo]:
    """sample_name -> {SampleType, Batch, Parasitemia, Run}. Run defaults to '' if absent from the manifest.

    Keyed by the manifest sample_name as written. ampseqQC keeps a manifest
    name that already matches, so the summary uses that spelling rather than a
    stripped one.

    generate_qc_report already validates SampleType before this script ever
    runs, so this shouldn't trigger in practice -- kept here for defense in
    depth in case this script is ever run against a manifest directly.
    """
    manifest: dict[str, ManifestInfo] = {}
    invalid: list[tuple[str, str]] = []
    for row in read_rows(manifest_path, delimiter="\t"):
        sample_name = row["sample_name"]
        sample_type = row.get("SampleType", "")
        if sample_type not in VALID_SAMPLE_TYPES:
            invalid.append((sample_name, sample_type))
        manifest[sample_name] = {
            "SampleType": sample_type,
            "Batch": row.get("Batch", ""),
            "Parasitemia": row.get("Parasitemia", ""),
            "Run": row.get("Run", ""),
        }

    if invalid:
        details = ", ".join(f"{sample_name} ('{sample_type}')" for sample_name, sample_type in invalid)
        raise ValueError(
            "SampleType in the manifest file must be one of three options: 'positive', 'negative', or "
            "'sample'. For missing data, insert 'NA'.\n"
            f"Invalid SampleType value(s) found for sample(s): {details}"
        )

    return manifest


def read_sample_read_counts(sample_read_counts_path: str) -> dict[str, str]:
    return {row["sample_name"]: row["PostprocessedReadCount"] for row in read_rows(sample_read_counts_path, delimiter=",")}


def compute_batch_pass_by_batch(
    summary_csv_path: str,
    polyclonal_information_path: str,
    neg_control_information_path: str,
    manifest: dict[str, ManifestInfo],
) -> dict[str, str]:
    """Batch -> "PASS", "CheckManually", or "NoControls".

    "PASS" requires every reaction of every positive control in the batch to
    have status "pass" (worst_status_by_sample_name) and the control to be
    absent from polyclonal_information (monoclonal), and every negative
    control in the batch to be absent from neg_control_information
    (uncontaminated). A batch with no positive controls, or no negative
    controls, gets "NoControls" instead of being evaluated. Anything else is
    "CheckManually".
    """
    status_by_sample_name = worst_status_by_sample_name(summary_csv_path)
    polyclonal_sample_names = {row["sample_name"] for row in read_rows(polyclonal_information_path, delimiter=",")}
    contaminated_sample_names = {row["sample_name"] for row in read_rows(neg_control_information_path, delimiter=",")}

    positive_names_by_batch: dict[str, set[str]] = {}
    negative_names_by_batch: dict[str, set[str]] = {}
    for sample_name, info in manifest.items():
        if info["SampleType"] == "positive":
            positive_names_by_batch.setdefault(info["Batch"], set()).add(sample_name)
        elif info["SampleType"] == "negative":
            negative_names_by_batch.setdefault(info["Batch"], set()).add(sample_name)

    batch_pass: dict[str, str] = {}
    for batch in {info["Batch"] for info in manifest.values()}:
        positive_names = positive_names_by_batch.get(batch, set())
        negative_names = negative_names_by_batch.get(batch, set())
        if not positive_names or not negative_names:
            batch_pass[batch] = "NoControls"
            continue
        positives_ok = all(
            status_by_sample_name.get(name) == "pass" and name not in polyclonal_sample_names
            for name in positive_names
        )
        negatives_ok = all(name not in contaminated_sample_names for name in negative_names)
        batch_pass[batch] = "PASS" if positives_ok and negatives_ok else "CheckManually"
    return batch_pass


def format_batch_summary(batch_pass_by_batch: dict[str, str]) -> str:
    """One string for the sequencing_run row. Batches stay distinct."""
    return ", ".join(f"{batch}: {value}" for batch, value in sorted(batch_pass_by_batch.items()))


def build_sample_row_data(
    qc_status_by_sample: dict[str, str],
    mean_prop_good_loci_by_sample: dict[str, float],
    name_by_terra_id: dict[str, str],
    manifest: dict[str, ManifestInfo],
    read_counts: dict[str, str],
    batch_pass_by_batch: dict[str, str],
    id_column: str,
) -> list[dict[str, str]]:
    row_data: list[dict[str, str]] = []
    for terra_id, status in qc_status_by_sample.items():
        # manifest and read counts are keyed by the QC sample_name, not the Terra id
        sample_name = name_by_terra_id[terra_id]
        info = manifest.get(sample_name, {})
        row_data.append(
            {
                id_column: terra_id,
                "Library_sample_name": sample_name,
                "sample_type": info.get("SampleType", ""),
                "batch": info.get("Batch", ""),
                "parasites_per_ul": info.get("Parasitemia", ""),
                "sequencing_run": info.get("Run", ""),
                "postprocessed_read_count": read_counts.get(sample_name, ""),
                "batch_pass": batch_pass_by_batch.get(info.get("Batch", ""), "CheckManually"),
                "Library_sample_qc_status": status,
                "mean_prop_good_loci": mean_prop_good_loci_by_sample.get(terra_id, ""),
            }
        )
    return row_data


def control_hit_id(sequencing_run_id: str, hit_type: str, control: str, target: str) -> str:
    """Terra entity names allow letters, numbers, underscores, dashes, and periods."""
    raw = f"{sequencing_run_id}__{hit_type}__{control}__{target}"
    return re.sub(r"[^A-Za-z0-9_.-]", "_", raw)


def build_control_hit_rows(
    sequencing_run_id: str,
    polyclonal_information_path: str,
    neg_control_information_path: str,
) -> list[dict]:
    """One row per sequencing run, control, and target over the threshold.

    Polyclonal tables repeat a target once per allele. Those rows collapse to
    one hit. Reads are the negative-control read count, or the sum of allele
    reads for a polyclonal target.
    """
    if not sequencing_run_id:
        return []

    hits: dict[tuple[str, str, str], dict] = {}

    for row in read_rows(neg_control_information_path, delimiter=","):
        control = row.get("sample_name", "")
        target = row.get("target_name", "")
        if not control or not target:
            continue
        key = (control, target, "contamination")
        hits[key] = {
            "control": control,
            "target": target,
            "hit_type": "contamination",
            "reads": row.get("OutputPostprocessing", ""),
        }

    polyclonal_reads: dict[tuple[str, str], float] = {}
    polyclonal_alleles: dict[tuple[str, str], str] = {}
    for row in read_rows(polyclonal_information_path, delimiter=","):
        control = row.get("sample_name", "")
        target = row.get("target_name", "")
        if not control or not target:
            continue
        key = (control, target)
        try:
            polyclonal_reads[key] = polyclonal_reads.get(key, 0.0) + float(row.get("reads") or 0)
        except ValueError:
            polyclonal_reads.setdefault(key, 0.0)
        if row.get("NumASVs_Meeting_Threshold"):
            polyclonal_alleles[key] = row["NumASVs_Meeting_Threshold"]

    for (control, target), reads in polyclonal_reads.items():
        hits[(control, target, "polyclonality")] = {
            "control": control,
            "target": target,
            "hit_type": "polyclonality",
            "reads": str(reads),
            "n_alleles": polyclonal_alleles.get((control, target), ""),
        }

    rows: list[dict] = []
    for (control, target, _hit_type), hit in sorted(hits.items()):
        row = {
            f"{CONTROL_HIT_ENTITY}_id": control_hit_id(sequencing_run_id, hit["hit_type"], control, target),
            "sequencing_run": entity_reference(SEQUENCING_RUN_ENTITY, sequencing_run_id),
            "control": hit["control"],
            "target": hit["target"],
            "hit_type": hit["hit_type"],
            "reads": hit["reads"],
        }
        if hit.get("n_alleles"):
            row["n_alleles"] = hit["n_alleles"]
        rows.append(row)
    return rows


def gcs_uri_for_local_file(local_path: str) -> str | None:
    """Recover the gs:// URI Cromwell localized this input from.

    The write task sees a local path. Terra file attributes need the bucket URI.
    """
    if not local_path:
        return None
    if local_path.startswith("gs://"):
        return local_path

    needles = {local_path}
    if os.path.exists(local_path):
        needles.add(os.path.realpath(local_path))
    basename = os.path.basename(local_path)
    scripts: list[str] = []
    for root in ("/cromwell_root", "/mnt/disks/cromwell_root", os.getcwd()):
        if not os.path.isdir(root):
            continue
        scripts.extend(glob.glob(os.path.join(root, "**/gcs_localization.sh"), recursive=True))
        scripts.extend(glob.glob(os.path.join(root, "**/gcs_delocalization.sh"), recursive=True))

    def uris_on_line(line: str) -> list[str]:
        return re.findall(r"gs://[^\s'\"]+", line)

    path_hits: list[str] = []
    name_hits: list[str] = []
    for script in scripts:
        try:
            text = open(script, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        for line in text.splitlines():
            uris = [uri for uri in uris_on_line(line) if uri.endswith("/" + basename)]
            if not uris:
                continue
            if any(needle in line for needle in needles):
                path_hits.extend(uris)
            elif basename in line:
                name_hits.extend(uris)

    for hits in (path_hits, name_hits):
        unique = list(dict.fromkeys(hits))
        if len(unique) == 1:
            return unique[0]
    return None


def build_sequencing_run_row(sequencing_run_id: str, batch_summary: str, qc_report_html: str) -> dict[str, str] | None:
    """HTML link and batch summary only. Review columns are not included."""
    if not sequencing_run_id:
        return None
    row: dict[str, str] = {
        f"{SEQUENCING_RUN_ENTITY}_id": sequencing_run_id,
        "batch_summary": batch_summary,
    }
    html_uri = gcs_uri_for_local_file(qc_report_html)
    if html_uri:
        row["qc_report_html"] = html_uri
    elif qc_report_html:
        print(
            f"WARNING: could not resolve a gs:// URI for '{qc_report_html}'; "
            "qc_report_html was not written onto sequencing_run."
        )
    assert_review_columns_untouched([row])
    return row


def assert_review_columns_untouched(rows: list[dict]) -> None:
    for row in rows:
        overlap = set(row).intersection(UNTOUCHED_RUN_COLUMNS)
        if overlap:
            raise ValueError(
                "QC write-back must leave run_decision, reviewer, and notes untouched; "
                f"refusing to write {sorted(overlap)}."
            )


def control_hit_belongs_to_run(entity: dict, sequencing_run_id: str) -> bool:
    attributes = entity.get("attributes") or {}
    if attribute_text(attributes.get("sequencing_run")) == sequencing_run_id:
        return True
    if attribute_text(attributes.get("sequencing_run_id")) == sequencing_run_id:
        return True
    prefix = re.sub(r"[^A-Za-z0-9_.-]", "_", sequencing_run_id) + "__"
    return str(entity.get("name", "")).startswith(prefix)


def list_entities(terra_workspace, entity_type: str) -> list[dict]:
    try:
        return terra_workspace.get_gcp_workspace_metrics(entity_type=entity_type, verbose=False) or []
    except Exception as exc:
        print(f"WARNING: could not list '{entity_type}' ({exc}); treating it as empty.")
        return []


def delete_stale_control_hits(terra_workspace, sequencing_run_id: str, keep_ids: set[str]) -> None:
    """Drop control_hit rows for this run that this QC pass no longer flags.

    A threshold change has to be able to clear a hit. Rows for other runs stay.
    """
    if not sequencing_run_id:
        return
    stale = [
        str(entity.get("name", ""))
        for entity in list_entities(terra_workspace, CONTROL_HIT_ENTITY)
        if entity.get("name") and entity.get("name") not in keep_ids and control_hit_belongs_to_run(entity, sequencing_run_id)
    ]
    for entity_name in stale:
        uri = (
            f"{terra_workspace.terra_link}/workspaces/{quote(terra_workspace.billing_project, safe='')}/"
            f"{quote(terra_workspace.workspace_name, safe='')}/entities/{CONTROL_HIT_ENTITY}/"
            f"{quote(entity_name, safe='')}"
        )
        try:
            response = terra_workspace.request_util.run_request(
                uri=uri,
                method="DELETE",
                accept_return_codes=[200, 204, 404],
            )
        except Exception as exc:
            print(f"WARNING: could not delete stale control_hit '{entity_name}' ({exc}).")
            continue
        if response.status_code not in (200, 204, 404):
            print(
                f"WARNING: could not delete stale control_hit '{entity_name}' "
                f"(HTTP {response.status_code})."
            )
        else:
            print(f"Deleted stale control_hit '{entity_name}'.")


def main() -> None:
    from ops_utils.request_util import RunRequest
    from ops_utils.terra_util import TerraWorkspace
    from ops_utils.token_util import Token

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True, help="Path to reprep_repool_summary.csv")
    parser.add_argument("--manifest", required=True, help="Path to the sample manifest TSV")
    parser.add_argument("--sample-read-counts", required=True, help="Path to sample_read_counts.csv")
    parser.add_argument("--polyclonal-information", required=True, help="Path to positive_control_polyclonal_info.csv")
    parser.add_argument("--neg-control-information", required=True, help="Path to negative_control_amplified_targets.csv")
    parser.add_argument("--qc-report-html", default="", help="Rendered QC report; its gs:// URI is written to sequencing_run")
    parser.add_argument("--workspace-namespace", required=True, help="Terra billing project")
    parser.add_argument("--workspace-name", required=True, help="Terra workspace name")
    parser.add_argument(
        "--entity-type",
        default="library_sample",
        help="Terra entity type for per-sample rows (default: library_sample)",
    )
    parser.add_argument(
        "--sequencing-run-id",
        default="",
        help="sequencing_run row this QC was launched from. Not inferred from the sample table.",
    )
    args = parser.parse_args()

    id_column = f"{args.entity_type}_id"
    sequencing_run_id = args.sequencing_run_id
    terra_workspace = TerraWorkspace(
        billing_project=args.workspace_namespace,
        workspace_name=args.workspace_name,
        request_util=RunRequest(token=Token()),
    )

    summary_names = {row["sample_name"] for row in read_rows(args.summary, delimiter=",")}
    entities = list_entities(terra_workspace, args.entity_type)
    terra_id_by_name = resolve_terra_ids(summary_names, entities, sequencing_run_id)
    name_by_terra_id = {terra_id: name for name, terra_id in terra_id_by_name.items()}

    manifest = read_manifest(manifest_path=args.manifest)
    batch_pass_by_batch = compute_batch_pass_by_batch(
        summary_csv_path=args.summary,
        polyclonal_information_path=args.polyclonal_information,
        neg_control_information_path=args.neg_control_information,
        manifest=manifest,
    )
    batch_summary = format_batch_summary(batch_pass_by_batch)

    table_data: dict = {}
    qc_status_by_sample = summarize_qc_status(args.summary, terra_id_by_name)
    if qc_status_by_sample:
        mean_prop_good_loci_by_sample = summarize_mean_prop_good_loci(args.summary, terra_id_by_name)
        read_counts = read_sample_read_counts(sample_read_counts_path=args.sample_read_counts)
        sample_rows = build_sample_row_data(
            qc_status_by_sample=qc_status_by_sample,
            mean_prop_good_loci_by_sample=mean_prop_good_loci_by_sample,
            name_by_terra_id=name_by_terra_id,
            manifest=manifest,
            read_counts=read_counts,
            batch_pass_by_batch=batch_pass_by_batch,
            id_column=id_column,
        )
        table_data[args.entity_type] = {"table_id_column": id_column, "row_data": sample_rows}
    else:
        print(f"No samples in summary CSV matched a Terra '{args.entity_type}' id; per-sample metrics were not written.")

    control_rows = build_control_hit_rows(
        sequencing_run_id=sequencing_run_id,
        polyclonal_information_path=args.polyclonal_information,
        neg_control_information_path=args.neg_control_information,
    )
    if sequencing_run_id:
        delete_stale_control_hits(
            terra_workspace,
            sequencing_run_id,
            {row[f"{CONTROL_HIT_ENTITY}_id"] for row in control_rows},
        )
    if control_rows:
        table_data[CONTROL_HIT_ENTITY] = {
            "table_id_column": f"{CONTROL_HIT_ENTITY}_id",
            "row_data": control_rows,
        }

    run_row = build_sequencing_run_row(sequencing_run_id, batch_summary, args.qc_report_html)
    if run_row:
        table_data[SEQUENCING_RUN_ENTITY] = {
            "table_id_column": f"{SEQUENCING_RUN_ENTITY}_id",
            "row_data": [run_row],
        }
    elif not sequencing_run_id:
        print(
            "No sequencing_run id was provided, so qc_report_html, batch_summary, and "
            "control_hit were not written. Launch QC from one sequencing_run row, or pass "
            "--sequencing-run-id. The sample table is never taken from that row."
        )

    if not table_data:
        print("Nothing to upsert.")
        return

    for config in table_data.values():
        assert_review_columns_untouched(config["row_data"])

    response = terra_workspace.upload_metadata_with_batch_upsert(table_data=table_data)
    print(
        f"Upserted QC metrics for {len(table_data.get(args.entity_type, {}).get('row_data', []))} "
        f"samples onto '{args.entity_type}' in {args.workspace_namespace}/{args.workspace_name} "
        f"(HTTP {response.status_code}). Batch summary: {batch_summary}. "
        f"control_hit rows: {len(control_rows)}."
    )


if __name__ == "__main__":
    main()
