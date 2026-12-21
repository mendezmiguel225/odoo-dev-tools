# Report PDF Preview

Development helper for Odoo 18. Instead of downloading a QWeb PDF report when
pressing *Print*, it opens the PDF in an in-app preview so you can check the
layout without cluttering your downloads folder.

## Usage

1. Open your user preferences and enable **PDF Debug Mode**.
2. Reload the page (the flag is read from `session_info` on load).
3. Launch any `qweb-pdf` report: it opens in the report viewer.
   - **View HTML / View PDF** switches between the PDF and its HTML version,
     useful to inspect the QWeb output.
   - **Print** still downloads the real PDF.

Users with the flag disabled see the standard behaviour.

## How it works

- `res.users.pdf_debug_mode` stores the flag; `ir.http.session_info` exposes it.
- A handler in the `ir.actions.report handlers` registry marks the action with
  `context.pdf_preview` and routes it through the HTML report viewer.
- `ReportAction` is patched to load the PDF URL in the iframe and to add the
  format toggle button.

## Notes

- Translations: Spanish in `i18n/es.po`.
- Tests: `odoo -i report_pdf_preview --test-tags /report_pdf_preview`.
