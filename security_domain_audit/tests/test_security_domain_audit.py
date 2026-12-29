from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.osv import expression
from odoo.tests import TransactionCase, new_test_user, tagged

MODES = ("read", "write", "create", "unlink")
MODULE = "odoo.addons.security_domain_audit.models.security_domain_audit"


@tagged("post_install", "-at_install")
class TestSecurityDomainAudit(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.audit = cls.env["security.domain.audit.tool"]
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Audit B"})
        cls.user = new_test_user(
            cls.env,
            login="audited",
            groups="base.group_user,base.group_partner_manager",
            company_id=cls.company_a.id,
            company_ids=[(6, 0, (cls.company_a + cls.company_b).ids)],
        )
        cls.group = cls.env["res.groups"].create({"name": "Audit group"})
        cls.user.groups_id += cls.group
        cls.partner_model = cls.env["ir.model"]._get("res.partner")
        # Sin reglas previas, los resultados solo dependen de las del test
        cls.env["ir.rule"].search(
            [("model_id.model", "in", ("res.partner", "res.users"))]
        ).active = False
        cls.partners = cls.env["res.partner"].create(
            [
                {"name": "AUDIT 1", "ref": "g", "function": "r"},
                {"name": "AUDIT 2", "ref": "g", "function": "x"},
                {"name": "AUDIT 3", "ref": "x", "function": "r"},
            ]
        )

    def _rule(self, domain, groups=None, model=None, **vals):
        return self.env["ir.rule"].create(
            {
                "name": "Audit rule",
                "model_id": (model or self.partner_model).id,
                "domain_force": domain,
                "groups": [(6, 0, groups.ids)] if groups else False,
                **vals,
            }
        )

    def _details(self, model="res.partner", company_ids=None):
        return self.audit.get_model_details(self.user.id, model, company_ids)

    def _core_ids(self, model, mode, company_ids):
        """Registros que las reglas del núcleo autorizan al usuario en ese modo.

        Solo reglas: ``_filtered_access`` comprobaría además los permisos.
        """
        env = self.audit._get_audit_env(self.user, company_ids)
        domain = env["ir.rule"]._compute_domain(model, mode)
        records = env[model].sudo().search([])
        if mode == "read":
            return set(records.search(domain or []).ids)
        return set(records.filtered_domain(domain or []).ids)

    def test_rpc_requires_settings_group(self):
        audit = self.audit.with_user(self.user)
        with self.assertRaises(AccessError):
            audit.search_audit_users()
        with self.assertRaises(AccessError):
            audit.get_user_audit_payload(self.user.id)
        with self.assertRaises(AccessError):
            audit.get_model_details(self.user.id, "res.partner")
        with self.assertRaises(AccessError):
            audit.search_records("res.partner", "AUDIT")
        with self.assertRaises(AccessError):
            audit.check_record(self.user.id, "res.partner", self.partners[0].id)

    def _search_users(self, *args, **kwargs):
        result = self.audit.search_audit_users(*args, **kwargs)
        return [user["id"] for user in result["users"]], result["has_more"]

    def test_audit_users_include_portal(self):
        portal = new_test_user(self.env, login="audit_portal", groups="base.group_portal")
        public = self.env.ref("base.public_user")
        result = self.audit.search_audit_users(
            first_ids=(portal + self.user + public).ids
        )
        users = {user["id"]: user for user in result["users"]}
        self.assertIn(portal.id, users)
        self.assertTrue(users[portal.id]["share"])
        self.assertFalse(users[self.user.id]["share"])
        self.assertNotIn(public.id, users)

    def test_search_users(self):
        portal, internal, other = (
            new_test_user(self.env, login=login, name=name, groups=group)
            for login, name, group in (
                ("zzaudit_1", "Aaa Zzaudit", "base.group_portal"),
                ("zzaudit_2", "Zzz Zzaudit", "base.group_user"),
                ("zzauditx3", "Zzz Other", "base.group_user"),
            )
        )
        # Los internos primero, aunque el de portal vaya antes por nombre
        self.assertEqual(
            self._search_users("zzaudit_"), ([internal.id, portal.id], False)
        )
        # Todas las palabras deben aparecer, en el nombre o en el login
        self.assertEqual(self._search_users("OTHER zzauditx"), ([other.id], False))
        self.assertEqual(self._search_users("other zzaudit_1"), ([], False))
        # El resultado se limita y avisa de que hay más
        self.assertEqual(self._search_users("zzaudit_", limit=1), ([internal.id], True))
        self.assertEqual(
            self._search_users("zzaudit_", limit=2), ([internal.id, portal.id], False)
        )

    def test_search_users_first(self):
        portal = new_test_user(self.env, login="audit_portal", groups="base.group_portal")
        first_ids = [portal.id, self.user.id]
        user_ids, has_more = self._search_users(first_ids=first_ids, limit=3)
        self.assertEqual(user_ids[:2], first_ids)
        self.assertEqual(len(set(user_ids)), len(user_ids))
        self.assertEqual(
            self._search_users(first_ids=first_ids, limit=1), ([portal.id], True)
        )
        # Un usuario que ya no se puede auditar no ocupa sitio
        portal.active = False
        self.assertEqual(
            self._search_users(first_ids=first_ids, limit=1)[0], [self.user.id]
        )

    def test_portal_user_audit(self):
        """Auditar a un usuario de portal no debe fallar por falta de ACL en menús."""
        portal = new_test_user(self.env, login="audit_portal2", groups="base.group_portal")
        self.audit.get_user_audit_payload(portal.id)
        for model in ("res.partner", "res.users", "ir.ui.menu"):
            details = self.audit.get_model_details(portal.id, model)
            self.assertFalse(any(menu["visible"] for menu in details["menus"]))
        self.audit.check_record(portal.id, "res.partner", portal.partner_id.id)

    def test_effective_domain_matches_core(self):
        self._rule("[('name', 'like', 'AUDIT')]")
        self._rule("[('ref', '=', 'g')]", self.group)
        self._rule("[('function', '=', 'r')]", self.env.ref("base.group_user"))
        self._rule("[('id', '=', 0)]", active=False)
        details = self._details()
        for mode in MODES:
            domain = details["modes"][mode]["effective_user_domain_list"]
            found = self.env["res.partner"].search(expression.normalize_domain(domain))
            self.assertEqual(
                set(found.ids), self._core_ids("res.partner", mode, None), mode
            )
            self.assertEqual(found, self.partners)

    def test_counts_are_independent(self):
        self._rule("[('name', 'like', 'AUDIT')]")
        self._rule("[('name', 'like', 'AUDIT'), ('ref', '=', 'g')]", self.group)
        # Regla de lectura que no debe alterar los recuentos de dominio puro
        self._rule(
            "[('function', '=', 'r')]",
            perm_write=False,
            perm_create=False,
            perm_unlink=False,
        )
        modes = self._details()["modes"]
        self.assertEqual(modes["write"]["global_count"], {"status": "ok", "value": 3})
        self.assertEqual(modes["write"]["user_groups_count"]["value"], 2)
        self.assertEqual(modes["write"]["effective_user_count"]["value"], 1)
        self.assertEqual(modes["read"]["global_count"]["value"], 2)
        self.assertEqual(modes["read"]["user_groups_count"]["value"], 2)
        self.assertEqual(modes["read"]["effective_user_count"]["value"], 1)

    def test_inherits_rules(self):
        self._rule("['!', ('ref', '=', 'secret')]")
        self._rule("[('name', 'like', 'AUD')]", self.group)
        partners = self.env["res.partner"].create(
            [{"name": "AUD ok"}, {"name": "AUD no", "ref": "secret"}]
        )
        users = self.env["res.users"].create(
            [
                {"name": p.name, "login": p.name, "partner_id": p.id}
                for p in partners
            ]
        )
        details = self._details("res.users")
        for mode in MODES:
            payload = details["modes"][mode]
            inherited = [r for r in payload["rules"] if r["inherited_from"]]
            # Desde Odoo 17 las reglas del padre se aplican en todos los modos
            self.assertEqual(len(inherited), 2)
            self.assertTrue(
                all(r["inherited_from"] == "res.partner" for r in inherited)
            )
            found = self.env["res.users"].search(
                expression.normalize_domain(payload["effective_user_domain_list"])
            )
            self.assertEqual(
                set(found.ids), self._core_ids("res.users", mode, None), mode
            )
            self.assertIn(users[0], found)
            self.assertNotIn(users[1], found)
            if mode == "read":
                self.assertEqual(payload["effective_user_count"]["value"], len(found))

    def test_companies(self):
        self._rule("[('company_id', 'in', company_ids)]")
        self.partners[0].company_id = self.company_a
        self.partners[1].company_id = self.company_b
        ids = {}
        for key, companies in (
            ("default", None),
            ("a", self.company_a.ids),
            ("both", (self.company_b + self.company_a).ids),
        ):
            payload = self._details(company_ids=companies)["modes"]["read"]
            ids[key] = self.partners.filtered_domain(
                expression.normalize_domain(payload["effective_user_domain_list"])
            )
        self.assertEqual(ids["default"], self.partners[0])
        self.assertEqual(ids["a"], self.partners[0])
        self.assertEqual(ids["both"], self.partners[:2])
        other = self.env["res.company"].create({"name": "Audit C"})
        with self.assertRaises(AccessError):
            self._details(company_ids=other.ids)

    def test_broken_rule_is_reported(self):
        good = self._rule("[('name', 'like', 'AUDIT')]", self.group)
        broken = self._rule("[('name', '=', 'x')]")
        # La restricción del modelo impide guardar un dominio erróneo
        self.env.cr.execute(
            "UPDATE ir_rule SET domain_force = %s WHERE id = %s",
            ("[('name', '=', user.no_existe)]", broken.id),
        )
        broken.invalidate_recordset()
        payload = self._details()["modes"]["read"]
        rules = {rule["id"]: rule for rule in payload["rules"]}
        self.assertTrue(rules[broken.id]["error"])
        self.assertFalse(rules[good.id]["error"])
        self.assertTrue(payload["global_domain_error"])
        self.assertFalse(payload["user_groups_domain_error"])
        self.assertTrue(payload["effective_user_domain_error"])
        self.assertEqual(payload["effective_user_count"]["status"], "rule_error")
        self.assertEqual(payload["user_groups_count"]["value"], 3)

    def test_count_failure_keeps_transaction(self):
        def _broken_search(self, *args, **kwargs):
            self.env.cr.execute("SELECT * FROM audit_missing_table")

        self.env["res.partner"].flush_model()
        with patch.object(
            type(self.env["res.partner"]), "_search", _broken_search
        ), self.assertLogs(MODULE, "WARNING"), self.assertLogs("odoo.sql_db", "ERROR"):
            result = self.audit._count_records(self.env["res.partner"], [])
        self.assertEqual(result["status"], "error")
        self.env.cr.execute("SELECT 1")
        self.assertEqual(self.env.cr.fetchone(), (1,))

    def test_count_limit(self):
        self._rule("[('name', 'like', 'AUDIT')]")
        with patch(f"{MODULE}.COUNT_LIMIT", 2):
            payload = self._details()["modes"]["read"]
        self.assertEqual(payload["global_count"], {"status": "limit", "value": 2})

    def test_no_read_access(self):
        self.env["ir.model.access"].search(
            [("model_id", "=", self.partner_model.id)]
        ).perm_read = False
        payload = self._details()["modes"]["read"]
        self.assertFalse(payload["has_model_access"])
        self.assertEqual(payload["effective_user_count"]["status"], "no_read")
        self.assertEqual(payload["global_count"]["status"], "ok")

    def test_access_sources(self):
        access = self.env["ir.model.access"]
        access.search([("model_id", "=", self.partner_model.id)]).active = False
        vals = {"name": "Audit", "model_id": self.partner_model.id}
        access.create([{**vals, "perm_read": True}])
        access.create(
            [{**vals, "group_id": self.group.id, "perm_read": True, "perm_write": True}]
        )
        sources = self._details()["access_sources"]
        name = self.group.display_name
        self.assertEqual(sources["perm_read"], {"groups": [name], "everyone": True})
        self.assertEqual(sources["perm_write"], {"groups": [name], "everyone": False})
        self.assertEqual(sources["perm_create"], {"groups": [], "everyone": False})

    def _check(self, record, company_ids=None):
        return self.audit.check_record(
            self.user.id, record._name, record.id, company_ids
        )

    def _codes(self, mode_data):
        return [reason["code"] for reason in mode_data["reasons"]]

    def test_check_record_rules(self):
        ref_rule = self._rule("[('ref', '=', 'g')]")
        group_rule = self._rule("[('function', '=', 'r')]", self.group)
        other_rule = self._rule(
            "[('function', '=', 'z')]", self.env.ref("base.group_user")
        )
        allowed, by_groups, by_global = (self._check(p) for p in self.partners)
        for mode in ("read", "write", "unlink"):
            data = allowed["modes"][mode]
            matches = {rule["id"]: rule["matches"] for rule in data["rules"]}
            self.assertEqual(
                matches,
                {ref_rule.id: True, group_rule.id: True, other_rule.id: False},
            )
            self.assertFalse(any(rule["blocks"] for rule in data["rules"]))
            self.assertEqual(self._codes(by_groups["modes"][mode]), ["group_rules"])
            self.assertEqual(self._codes(by_global["modes"][mode]), ["global_rule"])
            for partner, result in zip(self.partners, (allowed, by_groups, by_global)):
                self.assertEqual(
                    result["modes"][mode]["allowed"],
                    partner.id in self._core_ids("res.partner", mode, None),
                )
        self.assertTrue(allowed["modes"]["read"]["allowed"])
        self.assertEqual(allowed["modes"]["read"]["reasons"], [])

    def test_check_record_without_model_access(self):
        self.env["ir.model.access"].search(
            [("model_id", "=", self.partner_model.id)]
        ).perm_unlink = False
        modes = self._check(self.partners[0])["modes"]
        self.assertTrue(modes["read"]["allowed"])
        self.assertFalse(modes["unlink"]["allowed"])
        self.assertEqual(self._codes(modes["unlink"]), ["no_access"])

    def test_check_record_inherited_rule(self):
        rule = self._rule("[('ref', '!=', 'secret')]")
        user = new_test_user(self.env, login="audit_target")
        user.partner_id.ref = "secret"
        data = self._check(user)["modes"]["read"]
        self.assertFalse(data["allowed"])
        blocking = [r for r in data["rules"] if r["blocks"]]
        self.assertEqual([r["id"] for r in blocking], rule.ids)
        self.assertEqual(blocking[0]["inherited_from"], "res.partner")

    def test_inherited_rule_blocks_write(self):
        """En Odoo 18 la regla del padre bloquea la escritura del hijo."""
        self._rule("[('ref', '!=', 'secret')]", perm_read=False)
        self.env["ir.model.access"].create(
            {
                "name": "Audit users",
                "model_id": self.env["ir.model"]._get("res.users").id,
                "group_id": self.group.id,
                "perm_read": True,
                "perm_write": True,
            }
        )
        target = new_test_user(self.env, login="audit_target")
        target.partner_id.ref = "secret"
        self.env.flush_all()
        data = self._check(target)["modes"]["write"]
        self.assertFalse(data["allowed"])
        self.assertEqual(self._codes(data), ["global_rule"])
        blocking = [r for r in data["rules"] if r["blocks"]]
        self.assertEqual(blocking[0]["inherited_from"], "res.partner")
        self.assertFalse(target.with_user(self.user).has_access("write"))

    def test_check_record_company_and_archived(self):
        self._rule("[('company_id', 'in', company_ids + [False])]")
        partner = self.partners[0]
        partner.write({"company_id": self.company_b.id, "active": False})
        result = self._check(partner)
        self.assertTrue(result["archived"])
        self.assertFalse(result["modes"]["read"]["allowed"])
        self.assertEqual(
            result["inactive_company"],
            {"name": self.company_b.display_name, "allowed": True},
        )
        result = self._check(partner, (self.company_a + self.company_b).ids)
        self.assertFalse(result["inactive_company"])
        self.assertTrue(result["modes"]["read"]["allowed"])
        self.assertEqual(result["modes"]["read"]["reasons"], [])

    def test_check_record_broken_rule(self):
        rule = self._rule("[('name', '=', 'x')]")
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE ir_rule SET domain_force = %s WHERE id = %s",
            ("[('name', '=', user.no_existe)]", rule.id),
        )
        rule.invalidate_recordset()
        data = self._check(self.partners[0])["modes"]["read"]
        self.assertFalse(data["allowed"])
        self.assertEqual(self._codes(data), ["rule_error"])

    def test_check_record_custom_code(self):
        partner_class = type(self.env["res.partner"])
        original = partner_class._check_access

        def _denied(self, operation):
            # Solo se deniegan registros concretos: el permiso del modelo sigue
            if self._ids and operation == "write":
                return self, lambda: AccessError("custom")
            return original(self, operation)

        with patch.object(partner_class, "_check_access", _denied):
            data = self._check(self.partners[0])["modes"]["write"]
        self.assertFalse(data["allowed"])
        self.assertEqual(self._codes(data), ["custom_code"])

    def test_check_record_partial_read(self):
        self.env["ir.model.access"].search(
            [("model_id", "=", self.partner_model.id)]
        ).perm_read = False
        data = self._check(self.partners[0])["modes"]["read"]
        self.assertEqual(self._codes(data), ["no_access"])
        with patch.object(
            type(self.env["res.partner"]), "read", lambda self, fields: [{"id": self.id}]
        ):
            data = self._check(self.partners[0])["modes"]["read"]
        self.assertFalse(data["allowed"])
        self.assertEqual(self._codes(data), ["no_access", "partial_read"])

    def test_check_missing_record(self):
        partner = self.partners[0]
        partner_id = partner.id
        partner.unlink()
        result = self.audit.check_record(self.user.id, "res.partner", partner_id)
        self.assertFalse(result["exists"])

    def test_search_records(self):
        self.partners[1].active = False
        found = self.audit.search_records("res.partner", "AUDIT")
        self.assertLessEqual(set(self.partners.ids), {item["id"] for item in found})
        partner = self.partners[2]
        found = self.audit.search_records("res.partner", str(partner.id))
        self.assertEqual(found[0]["id"], partner.id)
        self.assertFalse(self.audit.search_records("res.partner", "9" * 30))

    def test_model_list_access(self):
        def _access():
            payload = self.audit.get_user_audit_payload(self.user.id)
            return {model["model"]: model["access"] for model in payload["models"]}[
                "res.partner"
            ]

        access = self.env["ir.model.access"].search(
            [("model_id", "=", self.partner_model.id)]
        )
        self.assertEqual(_access(), "read")
        access.perm_read = False
        self.assertEqual(_access(), "no_read")
        access.active = False
        self.assertFalse(_access())

    def test_model_list_perms(self):
        def _perms():
            payload = self.audit.get_user_audit_payload(self.user.id)
            return {model["model"]: model["perms"] for model in payload["models"]}[
                "res.partner"
            ]

        access = self.env["ir.model.access"].search(
            [("model_id", "=", self.partner_model.id)]
        )
        access.write(
            {
                "perm_read": True,
                "perm_write": False,
                "perm_create": False,
                "perm_unlink": False,
            }
        )
        self.assertEqual(
            _perms(),
            {
                "perm_read": True,
                "perm_write": False,
                "perm_create": False,
                "perm_unlink": False,
            },
        )
        access.perm_write = True
        self.assertTrue(_perms()["perm_write"])
        access.active = False
        self.assertFalse(any(_perms().values()))

    def test_menu_with_deleted_action(self):
        action = self.env["ir.actions.act_window"].create(
            {"name": "Audit partners", "res_model": "res.partner"}
        )
        doomed = action.copy({"name": "Audit doomed"})
        menu = self.env["ir.ui.menu"].create(
            {"name": "Audit menu", "action": f"ir.actions.act_window,{action.id}"}
        )
        broken_menu = self.env["ir.ui.menu"].create(
            {"name": "Audit broken", "action": f"ir.actions.act_window,{doomed.id}"}
        )
        self.env.flush_all()
        self.env.cr.execute("DELETE FROM ir_act_window WHERE id = %s", (doomed.id,))
        self.env.invalidate_all()
        # Las acciones existentes están en ormcache y aquí se borra por SQL
        self.env.registry.clear_cache()
        menus = {menu["id"]: menu for menu in self._details()["menus"]}
        self.assertEqual(menus[menu.id]["action_name"], "Audit partners")
        self.assertNotIn(broken_menu.id, menus)

    def test_query_based_report_is_countable(self):
        name = next(
            (
                name
                for name in ("sale.report", "purchase.report", "account.invoice.report")
                if name in self.env and self.env[name]._table_query is not None
            ),
            None,
        )
        if not name:
            self.skipTest("No hay informes basados en _table_query instalados")
        payload = self._details(name)["modes"]["read"]
        self.assertTrue(payload["domain_selector_supported"])
        self.assertEqual(payload["global_count"]["status"], "ok")
