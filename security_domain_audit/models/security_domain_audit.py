import logging
from collections import defaultdict
from datetime import date, datetime

from odoo import api, fields, models
from odoo.exceptions import AccessError
from odoo.osv import expression
from odoo.tools import escape_psql, sql
from odoo.tools.safe_eval import safe_eval

_logger = logging.getLogger(__name__)

# Máximo de registros que se cuentan por dominio: evita bloquear el worker.
COUNT_LIMIT = 10000
# Máximo de usuarios que se envían al buscador: puede haber miles de portal.
USER_LIMIT = 80

MENU_ACTION_MODEL_FIELDS = {
    "ir.actions.act_window": "res_model",
    "ir.actions.report": "model",
    "ir.actions.server": "model_name",
}


class SecurityDomainAudit(models.TransientModel):
    _name = "security.domain.audit.tool"
    _description = "Security Domain Audit"

    @api.model
    def _ensure_audit_rights(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(self.env._("Only Settings users can run this audit."))

    @api.model
    def _get_user(self, user_id):
        user = self.env["res.users"].browse(user_id).exists()
        if not user:
            raise AccessError(self.env._("The selected user does not exist."))
        return user

    @api.model
    def _get_audit_env(self, user, company_ids=None):
        """Entorno del usuario auditado con las compañías indicadas activas.

        Sin ``company_ids`` se usa solo su compañía actual, igual que hace el
        cliente web cuando no hay selección previa.
        """
        company_ids = list(company_ids or user.company_id.ids)
        if set(company_ids) - set(user.company_ids.ids):
            raise AccessError(
                self.env._("The selected companies are not allowed for the audited user.")
            )
        # La primera compañía de la lista es ``env.company``
        company_ids.sort(key=lambda company_id: company_id != user.company_id.id)
        return self.with_user(user.id).with_context(
            allowed_company_ids=company_ids,
            lang=user.lang or self.env.lang,
        ).env

    @api.model
    def search_audit_users(self, term="", first_ids=None, limit=USER_LIMIT):
        """Usuarios auditables que coinciden con la búsqueda, los internos primero.

        :param term: palabras que deben aparecer en el nombre o el login
        :param first_ids: usuarios que encabezan el resultado, en ese orden
        :return: ``{"users": [...], "has_more": bool}``
        """
        self._ensure_audit_rights()
        # Usuarios internos y de portal; se excluyen los públicos (anónimos)
        domain = [("active", "=", True)]
        public_group = self.env.ref("base.group_public", raise_if_not_found=False)
        if public_group:
            domain.append(("groups_id", "not in", public_group.ids))
        for word in (term or "").split():
            word = escape_psql(word)
            domain += ["|", ("name", "ilike", word), ("login", "ilike", word)]
        user_model = self.env["res.users"]
        users = user_model
        if first_ids:
            found = user_model.search(domain + [("id", "in", first_ids)])
            users = found.sorted(lambda user: first_ids.index(user.id))[:limit]
        # Uno más del límite para saber si quedan usuarios sin mostrar
        users += user_model.search(
            domain + [("id", "not in", users.ids)],
            order="share, name, id",
            limit=limit + 1 - len(users),
        )
        return {
            "users": [
                {
                    "id": user.id,
                    "name": user.display_name,
                    "login": user.login,
                    "share": user.share,
                }
                for user in users[:limit]
            ],
            "has_more": len(users) > limit,
        }

    @api.model
    def get_user_audit_payload(self, user_id):
        self._ensure_audit_rights()
        user = self._get_user(user_id)
        groups = user.groups_id.sorted(
            key=lambda g: (
                g.category_id.sequence,
                g.category_id.display_name or "",
                g.display_name,
            )
        )

        models_data = self._get_related_models(user)
        localized_user = user.with_context(lang=user.lang or self.env.lang)
        companies = localized_user.company_ids.sorted(key=lambda company: company.name or "")
        active_company = localized_user.company_id

        return {
            "user": {
                "id": user.id,
                "name": user.display_name,
                "login": user.login,
                "companies": [
                    {"id": company.id, "name": company.display_name}
                    for company in companies
                ],
                "active_company": (
                    {"id": active_company.id, "name": active_company.display_name}
                    if active_company
                    else False
                ),
            },
            "groups": [
                {
                    "id": group.id,
                    "name": group.display_name,
                    "category": group.category_id.display_name or self.env._("No category"),
                }
                for group in groups
            ],
            "group_count": len(groups),
            "models": models_data,
            "default_model": models_data[0]["model"] if models_data else False,
        }

    @api.model
    def get_model_details(self, user_id, model_name, company_ids=None):
        self._ensure_audit_rights()
        user = self._get_user(user_id)
        audit_env = self._get_audit_env(user, company_ids)
        if not model_name:
            return {}

        model = self.env["ir.model"]._get(model_name)
        if not model:
            raise AccessError(self.env._("The selected model does not exist."))
        if model_name not in self.env.registry.models:
            raise AccessError(
                self.env._("The selected model is not available in the current registry.")
            )

        access_records = self.env["ir.model.access"].sudo().search(
            [
                "|",
                ("group_id", "=", False),
                ("group_id", "in", user.groups_id.ids),
                ("model_id", "=", model.id),
            ]
        )
        access_summary = {
            "perm_read": any(access_records.mapped("perm_read")),
            "perm_write": any(access_records.mapped("perm_write")),
            "perm_create": any(access_records.mapped("perm_create")),
            "perm_unlink": any(access_records.mapped("perm_unlink")),
        }
        # Quién concede cada permiso: grupos del usuario o permisos sin grupo
        access_sources = {
            perm: {
                "groups": granting.group_id.mapped("display_name"),
                "everyone": any(not access.group_id for access in granting),
            }
            for perm in access_summary
            for granting in [access_records.filtered(perm)]
        }

        modes_payload = {}
        mode_rules_map = {}
        count_cache = {}
        mode_access_map = {
            "read": access_summary["perm_read"],
            "write": access_summary["perm_write"],
            "create": access_summary["perm_create"],
            "unlink": access_summary["perm_unlink"],
        }
        for mode in ("read", "write", "create", "unlink"):
            mode_rules = (
                audit_env["ir.rule"]
                ._get_rules(model_name, mode=mode)
                .sudo()
            )
            mode_rules_map[mode] = mode_rules
            modes_payload[mode] = self._build_mode_payload(
                audit_env,
                mode_rules,
                model_name,
                mode,
                mode_access_map[mode],
                count_cache,
            )

        related_group_ids = set(access_records.mapped("group_id").ids)
        for mode_rules in mode_rules_map.values():
            for rule in mode_rules:
                related_group_ids.update((rule.groups & user.groups_id).ids)

        related_groups = self.env["res.groups"].browse(list(related_group_ids)).sorted(
            key=lambda g: (
                g.category_id.sequence,
                g.category_id.display_name or "",
                g.display_name,
            )
        )

        related_groups_data = []
        for group in related_groups:
            group_access = access_records.filtered(lambda a: a.group_id == group)
            group_rule_count = sum(
                len(mode_rules.filtered(lambda r: group in r.groups))
                for mode_rules in mode_rules_map.values()
            )
            related_groups_data.append(
                {
                    "id": group.id,
                    "name": group.display_name,
                    "category": group.category_id.display_name or self.env._("No category"),
                    "access_entry_count": len(group_access),
                    "rule_count": group_rule_count,
                    "perm_read": any(group_access.mapped("perm_read")),
                    "perm_write": any(group_access.mapped("perm_write")),
                    "perm_create": any(group_access.mapped("perm_create")),
                    "perm_unlink": any(group_access.mapped("perm_unlink")),
                }
            )

        return {
            "model": {
                "id": model.id,
                "model": model.model,
                "name": model.name,
            },
            "access_summary": access_summary,
            "access_sources": access_sources,
            "record_check_supported": self._has_storage(audit_env[model_name]),
            "related_groups": related_groups_data,
            "menus": self._get_related_menus(user, model_name),
            "modes": modes_payload,
        }

    @api.model
    def _has_storage(self, model):
        return not model._abstract and (
            # Informes definidos por consulta: no tienen tabla ni vista propia
            model._table_query is not None
            or sql.table_exists(model.env.cr, model._table)
        )

    @api.model
    def _get_checkable_model(self, env, model_name):
        if model_name not in env.registry.models or not self._has_storage(
            env[model_name]
        ):
            raise AccessError(self.env._("The records of this model cannot be checked."))
        return env[model_name]

    @api.model
    def _get_record_label(self, record):
        """Nombre del registro, solo si quien audita puede leerlo."""
        try:
            record.check_access("read")
            return record.display_name or f"ID {record.id}"
        except AccessError:
            return f"ID {record.id}"

    @api.model
    def search_records(self, model_name, term="", limit=8):
        """Registros para el buscador, con los permisos de quien audita.

        Un número se interpreta también como id, aunque quien audita no pueda
        leer ese registro: en ese caso no se muestra su nombre.
        """
        self._ensure_audit_rights()
        model = self._get_checkable_model(self.env, model_name).with_context(
            active_test=False, allowed_company_ids=self.env.user.company_ids.ids
        )
        term = (term or "").strip()
        result = []
        # El límite evita salirse del entero de PostgreSQL
        if term.isdecimal() and int(term) < 2**31:
            record = model.browse(int(term))
            if record.sudo().exists():
                result.append({"id": record.id, "name": self._get_record_label(record)})
        if model.has_access("read"):
            known_ids = {item["id"] for item in result}
            result += [
                {"id": record_id, "name": name or f"ID {record_id}"}
                for record_id, name in model.name_search(term, limit=limit)
                if record_id not in known_ids
            ]
        return result

    @api.model
    def check_record(self, user_id, model_name, record_id, company_ids=None):
        """Explica si el usuario puede leer, modificar y eliminar un registro.

        El veredicto lo da el núcleo de Odoo; las reglas se evalúan aparte, una
        a una, para explicar el motivo.
        """
        self._ensure_audit_rights()
        user = self._get_user(user_id)
        audit_env = self._get_audit_env(user, company_ids)
        record = self._get_checkable_model(audit_env, model_name).browse(record_id)
        if not record.sudo().exists():
            return {"id": record_id, "exists": False}
        self.env.flush_all()

        sudo_record = record.sudo()
        active_name = record._active_name
        company_field = record._fields.get("company_id")
        company = (
            sudo_record.company_id
            if company_field and company_field.comodel_name == "res.company"
            else self.env["res.company"]
        )
        return {
            "id": record_id,
            "exists": True,
            "name": self._get_record_label(
                self.env[model_name]
                .with_context(allowed_company_ids=self.env.user.company_ids.ids)
                .browse(record_id)
            ),
            "archived": bool(active_name) and not sudo_record[active_name],
            "inactive_company": (
                {
                    "name": company.display_name,
                    "allowed": company in user.company_ids,
                }
                if company and company not in audit_env.companies
                else False
            ),
            "modes": {
                mode: self._check_record_mode(record, mode)
                for mode in ("read", "write", "unlink")
            },
        }

    @api.model
    def _check_record_mode(self, record, mode):
        rules = self._check_record_rules(record, mode)
        # Solo los permisos de ir.model.access, sin reglas ni código propio
        has_access = record.env["ir.model.access"].check(
            record._name, mode, raise_exception=False
        )
        allowed = False
        if has_access:
            try:
                with record.env.cr.savepoint():
                    # Veredicto del núcleo: permisos, reglas y _check_access propio
                    allowed = record.has_access(mode)
                    if allowed and mode == "read":
                        # Al leer, el núcleo filtra además en SQL
                        allowed = self._record_matches(
                            record,
                            record.env["ir.rule"]._compute_domain(record._name, mode),
                            mode,
                        )
            except AccessError:
                _logger.debug("%s is denied on %s", mode, record)
            except Exception as exc:
                _logger.info("Cannot check %s on %s: %s", mode, record, exc)

        reasons = []
        if not has_access:
            reasons.append({"code": "no_access", "rules": []})
        broken = [rule["name"] for rule in rules if rule["error"]]
        if broken:
            reasons.append({"code": "rule_error", "rules": broken})
        for rule in rules:
            if rule["blocks"] and rule["is_global"]:
                reasons.append({"code": "global_rule", "rules": [rule["name"]]})
        # Las reglas de grupo se combinan con OR dentro de cada modelo
        blocking_groups = defaultdict(list)
        for rule in rules:
            if rule["blocks"] and not rule["is_global"]:
                blocking_groups[rule["inherited_from"]].append(rule["name"])
        reasons += [
            {"code": "group_rules", "rules": names}
            for names in blocking_groups.values()
        ]
        if not allowed and not reasons:
            reasons.append({"code": "custom_code", "rules": []})
        if allowed and mode == "read" and not self._is_searchable(record):
            reasons.append({"code": "hidden_in_search", "rules": []})
        if not allowed and mode == "read" and self._can_read_anyway(record):
            reasons.append({"code": "partial_read", "rules": []})
        return {"allowed": allowed, "reasons": reasons, "rules": rules}

    @api.model
    def _check_record_rules(self, record, mode):
        """Evalúa cada regla, propia o heredada, sobre el registro."""
        env = record.env
        result = []
        sources = [(record._name, None, None)] + [
            (parent, parent, path)
            for parent, path in self._get_rule_parents(record)
        ]
        for rule_model, parent_model, parent_path in sources:
            rules_data = []
            for rule in env["ir.rule"]._get_rules(rule_model, mode=mode).sudo():
                (data,), global_domain, groups_domain = self._evaluate_rules(
                    env, rule, parent_model, parent_path
                )
                matches = None
                if not data["error"]:
                    try:
                        with env.cr.savepoint():
                            matches = self._record_matches(
                                record,
                                global_domain if data["is_global"] else groups_domain,
                                mode,
                            )
                    except Exception as exc:
                        _logger.info("Rule %s cannot be applied: %s", rule.id, exc)
                        data["error"] = str(exc)
                rules_data.append({**data, "matches": matches})
            group_rules = [rule for rule in rules_data if not rule["is_global"]]
            groups_block = bool(group_rules) and all(
                rule["matches"] is False for rule in group_rules
            )
            for rule in rules_data:
                rule["blocks"] = (
                    rule["matches"] is False if rule["is_global"] else groups_block
                )
            result += rules_data
        return result

    @api.model
    def _record_matches(self, record, domain, mode):
        """Comprueba el dominio igual que el núcleo: en SQL al leer, si no en Python."""
        if mode != "read":
            return bool(record.sudo().filtered_domain(domain))
        # _where_calc no pasa por los _search sobrescritos de cada modelo
        query = record.sudo()._where_calc(
            expression.AND([domain or [], [("id", "=", record.id)]]),
            active_test=False,
        )
        return bool(record.env.execute_query(query.select()))

    @api.model
    def _can_read_anyway(self, record):
        """Detecta modelos que permiten leer datos sin permiso sobre ellos.

        Por ejemplo, ``hr.employee`` devuelve los datos públicos del empleado.
        """
        field_name = "create_date" if "create_date" in record._fields else "id"
        # Con el valor en caché no se comprobarían las reglas
        record.invalidate_recordset()
        try:
            with record.env.cr.savepoint():
                return bool(record.read([field_name]))
        except Exception as exc:
            _logger.debug("%s cannot be read: %s", record, exc)
            return False

    @api.model
    def _is_searchable(self, record):
        domain = [("id", "=", record.id)]
        if record._active_name:
            domain.append((record._active_name, "in", [True, False]))
        try:
            with record.env.cr.savepoint():
                return bool(record.search_count(domain))
        except AccessError:
            return False

    @api.model
    def _get_related_menus(self, user, model_name):
        menu_model = self.env["ir.ui.menu"].with_user(user.id).with_company(
            user.company_id
        )
        # Los usuarios de portal no tienen ACL sobre ir.ui.menu: no ven ningún menú
        if menu_model.has_access("read"):
            visible_menu_ids = menu_model._visible_menu_ids(debug=False)
        else:
            visible_menu_ids = set()
        menus = (
            menu_model.sudo()
            .with_context(lang=self.env.lang, **{"ir.ui.menu.full_list": True})
            .search([])
        )
        menu_actions = self._get_menu_actions(menus)
        model_menus = menus.filtered(
            lambda menu: menu.id in menu_actions
            and menu_actions[menu.id]._name in MENU_ACTION_MODEL_FIELDS
            and menu_actions[menu.id][
                MENU_ACTION_MODEL_FIELDS[menu_actions[menu.id]._name]
            ]
            == model_name
        )

        related_menu_ids = set(model_menus.ids)
        for menu in model_menus:
            parent = menu.parent_id
            while parent:
                related_menu_ids.add(parent.id)
                parent = parent.parent_id

        model_menu_parent_ids = set(model_menus.mapped("parent_id").ids)
        related_menu_ids.update(
            menus.filtered(
                lambda menu: menu.id in menu_actions
                and menu_actions[menu.id]._name == "ir.actions.client"
                and menu.parent_id.id in model_menu_parent_ids
            ).ids
        )

        related_menus = menus.filtered(lambda menu: menu.id in related_menu_ids).sorted(
            key=lambda menu: (menu.complete_name or "", menu.id)
        )

        return [
            {
                "id": menu.id,
                "name": menu.name,
                "complete_name": menu.complete_name,
                "action_name": (
                    menu_actions[menu.id].name if menu.id in menu_actions else False
                ),
                "action_type": (
                    menu_actions[menu.id]._name if menu.id in menu_actions else False
                ),
                "visible": menu.id in visible_menu_ids,
            }
            for menu in related_menus
        ]

    @api.model
    def _get_menu_actions(self, menus):
        """Acción existente de cada menú, con prefetch compartido por tipo.

        Los menús que apuntan a una acción borrada no aparecen en el resultado.
        """
        action_ids_by_type = defaultdict(list)
        action_refs = {}
        for menu in menus:
            action = menu.action
            if action:
                action_ids_by_type[action._name].append(action.id)
                action_refs[menu.id] = (action._name, action.id)
        existing_actions = {
            (action._name, action.id): action
            for action_type, action_ids in action_ids_by_type.items()
            for action in menus.env[action_type].browse(action_ids).exists()
        }
        return {
            menu_id: existing_actions[ref]
            for menu_id, ref in action_refs.items()
            if ref in existing_actions
        }

    @api.model
    def _get_related_models(self, user):
        models = self.env["ir.model"].sudo().search([])
        user_groups = user.groups_id

        perms = ("perm_read", "perm_write", "perm_create", "perm_unlink")
        access_by_model = {}
        perms_by_model = {}
        for model in models:
            user_access = model.access_ids.filtered(
                lambda access: access.active
                and (not access.group_id or access.group_id in user_groups)
            )
            perms_by_model[model.id] = {
                perm: any(user_access.mapped(perm)) for perm in perms
            }
            if any(user_access.mapped("perm_read")):
                access_by_model[model.id] = "read"
            elif any(access[perm] for access in user_access for perm in perms):
                access_by_model[model.id] = "no_read"
        rule_models = models.filtered(
            lambda model: model.rule_ids.filtered(
                lambda rule: (
                    rule.active
                    and (not rule.groups or rule.groups & user_groups)
                    and any(
                        (
                            rule.perm_read,
                            rule.perm_write,
                            rule.perm_create,
                            rule.perm_unlink,
                        )
                    )
                )
            )
        )
        rule_model_ids = set(rule_models.ids)

        return [
            {
                "id": model.id,
                "name": model.name,
                "model": model.model,
                "access": access_by_model.get(model.id, False),
                "from_rules": model.id in rule_model_ids,
                "perms": perms_by_model[model.id],
            }
            for model in models.sorted(key=lambda m: (m.name or "", m.model or ""))
        ]

    @api.model
    def _evaluate_rules(self, audit_env, rules, parent_model=None, parent_path=None):
        """Evalúa las reglas una a una para poder señalar las que fallan.

        :param parent_model: modelo padre (``_inherits``) del que vienen
        :param parent_path: campos que enlazan con ese modelo padre
        :return: tupla (datos de reglas, dominio global, dominio de grupos). Un
            dominio es ``None`` si alguna de sus reglas no se puede evaluar.
        """
        eval_context = audit_env["ir.rule"]._eval_context()
        global_domains = []
        group_domains = []
        rules_data = []
        for rule in rules:
            # Los nombres se muestran en el idioma de quien audita
            rule = rule.with_context(lang=self.env.lang)
            is_global = not rule.groups
            error = False
            domain = []
            try:
                with audit_env.cr.savepoint():
                    domain = expression.normalize_domain(
                        safe_eval(rule.domain_force, eval_context)
                        if rule.domain_force
                        else []
                    )
            except Exception as exc:
                _logger.info("Rule %s cannot be evaluated: %s", rule.id, exc)
                error = str(exc)
                domain = None
            if domain is not None and parent_path:
                domain = self._wrap_parent_domain(domain, parent_path)
            (global_domains if is_global else group_domains).append(domain)
            rules_data.append(
                {
                    "id": rule.id,
                    "name": rule.name,
                    "is_global": is_global,
                    "inherited_from": parent_model or False,
                    "groups": rule.groups.mapped("display_name"),
                    "domain": rule.domain_force if error else str(domain),
                    "error": error,
                    "perm_read": bool(rule.perm_read),
                    "perm_write": bool(rule.perm_write),
                    "perm_create": bool(rule.perm_create),
                    "perm_unlink": bool(rule.perm_unlink),
                }
            )

        def _combine(operator, domains):
            if None in domains:
                return None
            return operator(domains) if domains else []

        return (
            rules_data,
            _combine(expression.AND, global_domains),
            _combine(expression.OR, group_domains),
        )

    @api.model
    def _get_rule_parents(self, model, path=()):
        """Modelos padre (``_inherits``) cuyas reglas también se aplican.

        Desde Odoo 17, ``ir.rule._compute_domain`` añade las reglas de los
        padres, de forma recursiva, en todos los modos.

        :return: lista de ``(modelo padre, campos hasta llegar a él)``
        """
        parents = []
        for parent_model, parent_field in model._inherits.items():
            parent_path = (*path, parent_field)
            parents.append((parent_model, parent_path))
            parents += self._get_rule_parents(model.env[parent_model], parent_path)
        return parents

    @api.model
    def _wrap_parent_domain(self, domain, parent_path):
        """Expresa un dominio del modelo padre en términos del modelo hijo.

        Igual que el núcleo: ``[(campo_padre, 'any', dominio)]``.
        """
        for field_name in reversed(parent_path):
            domain = [(field_name, "any", domain)]
        return domain

    @api.model
    def _build_mode_payload(
        self, audit_env, rules, model_name, mode, has_model_access, count_cache
    ):
        audit_model = audit_env[model_name]
        has_storage = self._has_storage(audit_model)

        rules_data, global_domain, groups_domain = self._evaluate_rules(
            audit_env, rules
        )
        effective_parts = [global_domain, groups_domain]

        for parent_model, parent_path in self._get_rule_parents(audit_model):
            parent_rules = (
                audit_env["ir.rule"]._get_rules(parent_model, mode=mode).sudo()
            )
            parent_data, parent_global, parent_groups = self._evaluate_rules(
                audit_env, parent_rules, parent_model, parent_path
            )
            rules_data += parent_data
            effective_parts += [parent_global, parent_groups]

        if None in effective_parts:
            effective_domain = None
        else:
            effective_parts = [part for part in effective_parts if part]
            effective_domain = (
                expression.AND(effective_parts) if effective_parts else []
            )

        def _count(domain, as_user=False):
            if not has_storage:
                return {"status": "unsupported", "value": False}
            if domain is None:
                return {"status": "rule_error", "value": False}
            key = (as_user, repr(domain))
            if key not in count_cache:
                count_cache[key] = self._count_records(audit_model, domain, as_user)
            return count_cache[key]

        payload = {
            "rules": rules_data,
            "rule_count": len(rules_data),
            "has_model_access": bool(has_model_access),
            "domain_selector_supported": has_storage and bool(audit_model._fields),
            "global_count": _count(global_domain),
            "user_groups_count": _count(groups_domain),
            "effective_user_count": _count(effective_domain, as_user=True),
        }
        for name, domain in (
            ("global_domain", global_domain),
            ("user_groups_domain", groups_domain),
            ("effective_user_domain", effective_domain),
        ):
            domain_ui = self._domain_for_ui(domain)
            payload.update(
                {
                    name: str(domain_ui),
                    f"{name}_list": domain_ui,
                    f"{name}_error": domain is None,
                }
            )
        return payload

    @api.model
    def _count_records(self, audit_model, domain, as_user=False):
        """Cuenta los registros de un dominio, con un máximo de COUNT_LIMIT.

        Por defecto cuenta el dominio puro. Con ``as_user`` cuenta solo los que
        el usuario auditado puede leer (permisos y reglas de lectura incluidos).
        """
        limit = COUNT_LIMIT + 1
        sudo_model = audit_model.sudo()
        try:
            with audit_model.env.cr.savepoint():
                if not as_user:
                    count = sudo_model.search_count(domain, limit=limit)
                elif not audit_model.has_access("read"):
                    return {"status": "no_read", "value": False}
                elif (
                    type(audit_model)._search is not models.BaseModel._search
                    and sudo_model.search_count(domain, limit=limit) > COUNT_LIMIT
                ):
                    # Modelos como mail.message filtran en Python todos los ids
                    return {"status": "too_many", "value": False}
                else:
                    # Las reglas se evalúan como superusuario, igual que Odoo
                    query = sudo_model._search(domain)
                    count = audit_model.search_count([("id", "in", query)], limit=limit)
        except AccessError:
            return {"status": "no_read", "value": False}
        except Exception:
            _logger.warning(
                "Cannot count %s with domain %s",
                audit_model._name,
                domain,
                exc_info=True,
            )
            return {"status": "error", "value": False}
        if count > COUNT_LIMIT:
            return {"status": "limit", "value": COUNT_LIMIT}
        return {"status": "ok", "value": count}

    @api.model
    def _domain_for_ui(self, domain):
        try:
            normalized = expression.normalize_domain(domain or [])
        except Exception:
            normalized = []
        return self._sanitize_domain_value(normalized)

    @api.model
    def _sanitize_domain_value(self, value):
        # DomainSelector expects plain serializable values. Recordsets, dates and
        # other python objects from safe_eval can break client-side parsing.
        if isinstance(value, list):
            return [self._sanitize_domain_value(v) for v in value]
        if isinstance(value, tuple):
            return [self._sanitize_domain_value(v) for v in value]
        if isinstance(value, set):
            return [self._sanitize_domain_value(v) for v in value]
        if isinstance(value, models.BaseModel):
            return value.id if len(value) == 1 else value.ids
        if isinstance(value, datetime):
            return fields.Datetime.to_string(value)
        if isinstance(value, date):
            return fields.Date.to_string(value)
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        return str(value)
