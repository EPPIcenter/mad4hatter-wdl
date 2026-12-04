version 1.0

task generate_qc_report {
    input {
        # Mad4hatter pipeline outputs for a single run, passed individually
        # rather than as a zip so they map cleanly onto Terra data table columns.
        File sample_coverage_postprocessed
        File amplicon_coverage_postprocessed
        File allele_data
        File allele_data_collapsed
        File amplicon_info
        File resmarker_table
        File resmarker_microhaplotype_table
        File manifest
        Boolean standardise_sample_name = true
        Int read_threshold = 100
        Int read_filter = 0
        Float af_filter = 0.01
        Int negative_control_read_threshold = 50
        Float reprep_threshold = 0.5
        Float repool_threshold = 0.75
        String allele_col = "pseudocigar_masked"
        Int long_target_threshold = 275
        Boolean filter_wsaf_final_allele_table = true
        Boolean reaction_as_pool = false
        String docker_image
    }

    command <<<
        set -euo pipefail

        # ampseqQC::render_qc_report() assigns reactions from its panel settings.
        # It has no reaction_as_pool argument; the old quarto file did.
        if [ "~{reaction_as_pool}" = "true" ]; then
            echo "reaction_as_pool=true is not supported by ampseqQC::render_qc_report(). Leave reaction_as_pool false so the package panel settings are used." >&2
            exit 1
        fi

        # Names read_mad4hatter_results() expects. The task inputs are the
        # postprocessed coverage files from Mad4Hatter.
        mkdir -p results/panel_information results/resistance_marker_module QC_report
        cp "~{sample_coverage_postprocessed}" results/sample_coverage.txt
        cp "~{amplicon_coverage_postprocessed}" results/amplicon_coverage.txt
        cp "~{allele_data}" results/allele_data.txt
        cp "~{allele_data_collapsed}" results/allele_data_collapsed.txt
        cp "~{amplicon_info}" results/panel_information/amplicon_info.tsv
        cp "~{resmarker_table}" results/resistance_marker_module/resmarker_table.txt
        cp "~{resmarker_microhaplotype_table}" results/resistance_marker_module/resmarker_microhaplotype_table.txt

        export MANIFEST_FILE="~{manifest}"
        export STANDARDISE_SAMPLE_NAME="~{standardise_sample_name}"
        export READ_THRESHOLD="~{read_threshold}"
        export READ_FILTER="~{read_filter}"
        export AF_FILTER="~{af_filter}"
        export NEGATIVE_CONTROL_READ_THRESHOLD="~{negative_control_read_threshold}"
        export REPREP_THRESHOLD="~{reprep_threshold}"
        export REPOOL_THRESHOLD="~{repool_threshold}"
        export ALLELE_COL="~{allele_col}"
        export LONG_TARGET_THRESHOLD="~{long_target_threshold}"
        export FILTER_WSAF_FINAL_ALLELE_TABLE="~{filter_wsaf_final_allele_table}"

        Rscript - <<'RS'
        manifest_file <- Sys.getenv("MANIFEST_FILE")
        standardise_sample_name <- as.logical(Sys.getenv("STANDARDISE_SAMPLE_NAME"))
        ampseqQC::render_qc_report(
            results_dir = "results",
            manifest_file = manifest_file,
            output_dir = "QC_report",
            output_file = "qc_report.html",
            standardise_sample_name = standardise_sample_name,
            read_threshold = as.integer(Sys.getenv("READ_THRESHOLD")),
            read_filter = as.integer(Sys.getenv("READ_FILTER")),
            af_filter = as.numeric(Sys.getenv("AF_FILTER")),
            negative_control_read_threshold = as.integer(Sys.getenv("NEGATIVE_CONTROL_READ_THRESHOLD")),
            reprep_threshold = as.numeric(Sys.getenv("REPREP_THRESHOLD")),
            repool_threshold = as.numeric(Sys.getenv("REPOOL_THRESHOLD")),
            allele_col = Sys.getenv("ALLELE_COL"),
            long_target_threshold = as.integer(Sys.getenv("LONG_TARGET_THRESHOLD")),
            filter_wsaf_final_allele_table = as.logical(Sys.getenv("FILTER_WSAF_FINAL_ALLELE_TABLE"))
        )

        # render_qc_report() does not write sample_read_counts.csv. The Terra
        # write-back still records one postprocessed read count per sample, using
        # the same standardised names as the summary table.
        manifest <- ampseqQC::read_manifest(manifest_file)
        results <- ampseqQC::read_mad4hatter_results(
            "results",
            standardise_sample_name = standardise_sample_name,
            manifest_sample_names = manifest$sample_name
        )
        coverage <- results$sample_coverage
        if (!all(c("sample_name", "stage", "reads") %in% names(coverage))) {
            stop("sample_coverage.txt must have sample_name, stage, and reads columns.")
        }
        coverage$reads <- suppressWarnings(as.numeric(coverage$reads))
        post <- coverage[coverage$stage == "OutputPostprocessing", c("sample_name", "reads"), drop = FALSE]
        if (nrow(post) == 0) {
            counts <- data.frame(sample_name = character(), PostprocessedReadCount = numeric())
        } else {
            counts <- aggregate(reads ~ sample_name, data = post, FUN = function(x) x[[1]])
            names(counts) <- c("sample_name", "PostprocessedReadCount")
        }
        write.csv(counts, "QC_report/sample_read_counts.csv", row.names = FALSE)
        RS
    >>>

    output {
        File qc_report_html = "QC_report/qc_report.html"
        File reprep_repool_summary = "QC_report/reprep_repool_summary.csv"
        File samples_to_repool = "QC_report/samples_to_repool.csv"
        File samples_to_reprep = "QC_report/samples_to_reprep.csv"
        File polyclonal_information = "QC_report/positive_control_polyclonal_info.csv"
        File neg_control_information = "QC_report/negative_control_amplified_targets.csv"
        File missing_samples_report = "QC_report/missing_samples_report.csv"
        File missing_targets_report = "QC_report/missing_targets_report.csv"
        File filtered_allele_data = "QC_report/allele_data_filtered.txt"
        File filtered_collapsed_allele_data = "QC_report/allele_data_collapsed_filtered.txt"
        File filtered_resmarker_table = "QC_report/resmarker_table_filtered.txt"
        File filtered_resmarker_microhaplotype_table = "QC_report/resmarker_microhaplotype_table_filtered.txt"
        File sample_read_counts = "QC_report/sample_read_counts.csv"
    }

    runtime {
        docker: docker_image
        cpu: 2
        memory: "8 GB"
    }
}
