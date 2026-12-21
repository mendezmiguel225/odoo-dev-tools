import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { ReportAction } from "@web/webclient/actions/reports/report_action";
import { getReportUrl } from "@web/webclient/actions/reports/utils";
import { session } from "@web/session";
import { browser } from "@web/core/browser/browser";
import { onWillDestroy, useEffect, useState } from "@odoo/owl";

// Fallback so the toggle button never stays locked if the iframe fires no load event.
const LOAD_TIMEOUT_MS = 10000;

async function pdfPreviewHandler(action) {
    if (
        session.pdf_debug_mode &&
        action.report_type === "qweb-pdf" &&
        !(action.context && action.context.pdf_preview)
    ) {
        action.context = { ...action.context, pdf_preview: true };
        action.report_type = "qweb-html";
    }
    // Always false: let the standard report flow continue.
    return false;
}


patch(ReportAction.prototype, {
    setup() {
        super.setup(...arguments);
        const isPdfPreview = Boolean(this.props.action.context?.pdf_preview);
        this.previewState = useState({ isPdf: isPdfPreview, loading: false });
        this.loadTimeout = null;
        onWillDestroy(() => browser.clearTimeout(this.loadTimeout));
        if (isPdfPreview) {
            this.props.action.report_type = "qweb-pdf";
            this.reportUrl = getReportUrl(this.props.action, "pdf", this.props.action.context);
            useEffect(
                (el) => {
                    if (!el) return;
                    const parent = el.parentElement;
                    if (!parent) return;
                    const guard = (ev) => {
                        if (ev.target !== el) {
                            return;
                        }
                        browser.clearTimeout(this.loadTimeout);
                        this.previewState.loading = false;
                        if (!el.contentDocument) {
                            ev.stopPropagation();
                        }
                    };
                    parent.addEventListener("load", guard, true);
                    return () => parent.removeEventListener("load", guard, true);
                },
                () => [this.iframe.el]
            );
        }
    },

    toggleReportFormat() {
        if (!this.iframe.el || this.previewState.loading) {
            return;
        }
        this.previewState.loading = true;
        this.loadTimeout = browser.setTimeout(() => {
            this.previewState.loading = false;
        }, LOAD_TIMEOUT_MS);
        const newFormat = this.previewState.isPdf ? "html" : "pdf";
        this.iframe.el.src = getReportUrl(this.props.action, newFormat, this.props.action.context);
        this.previewState.isPdf = !this.previewState.isPdf;
    },
});

registry.category("ir.actions.report handlers").add("pdf_preview_handler", pdfPreviewHandler);