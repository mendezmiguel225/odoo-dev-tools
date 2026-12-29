from odoo.tests import HttpCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestSecurityDomainAuditUi(HttpCase):
    def test_client_action_renders(self):
        """El auditor se pinta y permite revisar un modelo y un registro."""
        partner = self.env["res.partner"].create({"name": "AUDIT UI partner"})
        new_test_user(
            self.env, login="audit_ui", name="AUDIT UI user", groups="base.group_user"
        )
        code = """
            const waitFor = async (selector, root = document) => {
                for (let i = 0; i < 200; i++) {
                    const el = root.querySelector(selector);
                    if (el) {
                        return el;
                    }
                    await new Promise((resolve) => setTimeout(resolve, 50));
                }
                throw new Error("Element not found: " + selector);
            };
            const waitForText = async (selector, text, exact = false) => {
                for (let i = 0; i < 200; i++) {
                    const el = [...document.querySelectorAll(selector)].find((node) =>
                        exact ? node.textContent.trim() === text : node.textContent.includes(text)
                    );
                    if (el) {
                        return el;
                    }
                    await new Promise((resolve) => setTimeout(resolve, 50));
                }
                throw new Error("Text not found: " + text);
            };
            (async () => {
                await waitForText(".o_sdi_header_info strong", "(");
                const userInput = document.querySelector("#o_sdi_user");
                userInput.focus();
                userInput.value = "audit_ui";
                userInput.dispatchEvent(new InputEvent("input", { bubbles: true }));
                const userOption = await waitForText(
                    ".o-autocomplete--dropdown-item", "AUDIT UI user"
                );
                userOption.querySelector("a").click();
                await waitForText(".o_sdi_header_info strong", "AUDIT UI user (audit_ui)");
                const search = await waitFor(".o_sdi_model_search");
                search.value = "res.partner";
                search.dispatchEvent(new Event("input", { bubbles: true }));
                // res.partner.bank, res.partner.category... también coinciden
                const modelName = await waitForText(
                    ".o_security_audit_sidebar_list button .small", "res.partner", true
                );
                modelName.closest("button").click();
                await waitFor(".o_sdi_access .o_sdi_access_tile");
                await waitFor(".o_sdi_record .o_sdi_user_select input");
                await waitForText(".card-header", "Record rules");
                const recordInput = document.querySelector(".o_sdi_record input");
                recordInput.focus();
                recordInput.value = "%(partner_id)s";
                recordInput.dispatchEvent(new InputEvent("input", { bubbles: true }));
                const option = await waitForText(
                    ".o_sdi_record .o-autocomplete--dropdown-item", "AUDIT UI partner"
                );
                option.querySelector("a").click();
                await waitFor(".o_sdi_record .o_sdi_access_tile");
                console.log("test successful");
            })().catch((error) => console.error(error.message));
        """ % {"partner_id": partner.id}
        self.browser_js(
            "/odoo/action-security_domain_audit.action_security_domain_audit",
            code,
            login="admin",
            timeout=90,
        )
