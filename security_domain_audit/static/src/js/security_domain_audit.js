/** @odoo-module **/

import { Component, onMounted, useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { DomainSelector } from "@web/core/domain_selector/domain_selector";
import { useService } from "@web/core/utils/hooks";
import { sprintf, unaccent } from "@web/core/utils/strings";
import { _t } from "@web/core/l10n/translation";
import { session } from "@web/session";
import { user as currentUser } from "@web/core/user";

const AUDIT_MODEL = "security.domain.audit.tool";
const SELECTION_STORAGE_KEY = "security_domain_audit.selection";
const RECENT_USERS_STORAGE_KEY = `security_domain_audit.recent_users.${session.db}.${currentUser.userId}`;
const MAX_RECENT_USERS = 5;

/** AutoComplete con selección del texto al hacer clic y lista desplazable. */
export class UserAutoComplete extends AutoComplete {
    setup() {
        super.setup();
        useEffect(
            () => {
                const active = this.root.el.querySelector(".ui-state-active");
                if (active) {
                    active.scrollIntoView({ block: "nearest" });
                }
            },
            () => [this.state.navigationRev]
        );
    }

    onInputClick() {
        super.onInputClick();
        // Al escribir se sustituye el usuario actual en vez de añadirse texto
        if (this.inputRef.el.value === this.props.value) {
            this.inputRef.el.select();
        }
    }
}

export class SecurityDomainAudit extends Component {
    static template = "security_domain_audit.SecurityDomainAudit";
    static components = { DomainSelector, UserAutoComplete };

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.action = useService("action");
        const savedSelection = this._getSavedSelection();
        this.state = useState({
            loading: true,
            users: [],
            userInputKey: 0,
            groupCount: 0,
            models: [],
            modelSearch: "",
            onlyAccessible: false,
            onlyWithoutRules: false,
            permFilters: [],
            selectedUserId: savedSelection.userId || false,
            selectedModel: savedSelection.model || false,
            auditUser: null,
            companyIds: [],
            details: null,
            record: null,
            recordCheck: null,
            recordLoading: false,
            recordInputKey: 0,
        });
        this.recordSequence = 0;
        this.loadSequence = 0;
        this.detailsSequence = 0;

        // Sin bloquear el primer pintado: el detalle puede ser lento
        onMounted(() => {
            this._loadUsers();
        });
    }

    get modeRows() {
        if (!this.state.details || !this.state.details.modes) {
            return [];
        }
        return ["read", "write", "create", "unlink"].map((mode) => ({
            mode,
            payload: this.state.details.modes[mode],
        }));
    }

    /** Textos usados en expresiones de la plantilla, que OWL no traduce. */
    get text() {
        return {
            yes: _t("Yes"),
            no: _t("No"),
            allowed: _t("Allowed"),
            denied: _t("Denied"),
            can: _t("Can"),
            cannot: _t("Cannot"),
            global: _t("Global"),
            group: _t("Group"),
            groups: _t("Groups"),
            theoretical: _t("Theoretical"),
            removeRecord: _t("Remove record"),
            userPlaceholder: _t("Search by name or login..."),
            recordPlaceholder: _t("Search by name or ID..."),
        };
    }

    get accessibleModelCount() {
        return this.state.models.filter((model) => model.access).length;
    }

    get accessTiles() {
        const { access_summary: summary, access_sources: sources } = this.state.details;
        return [
            { perm: "perm_read", label: _t("Read"), icon: "fa-eye" },
            { perm: "perm_write", label: _t("Write"), icon: "fa-pencil" },
            { perm: "perm_create", label: _t("Create"), icon: "fa-plus" },
            { perm: "perm_unlink", label: _t("Delete"), icon: "fa-trash" },
        ].map((tile) => ({
            ...tile,
            allowed: summary[tile.perm],
            sources: [
                ...(sources[tile.perm].everyone ? [_t("Everyone (access right without group)")] : []),
                ...sources[tile.perm].groups,
            ],
        }));
    }

    get accessVerdict() {
        const tiles = this.accessTiles;
        const allowed = tiles.filter((tile) => tile.allowed);
        if (!allowed.length) {
            return { level: "none", icon: "fa-ban", label: _t("No access") };
        }
        if (allowed.length === tiles.length) {
            return { level: "full", icon: "fa-check-circle", label: _t("Full access") };
        }
        if (!tiles[0].allowed) {
            return {
                level: "partial",
                icon: "fa-exclamation-circle",
                label: _t("Partial access, without read"),
            };
        }
        return {
            level: "partial",
            icon: "fa-adjust",
            label: allowed.length === 1 ? _t("Read only") : _t("Partial access"),
        };
    }

    /** Permisos de ACL mostrados como badges y filtros en la lista de modelos. */
    get modelPerms() {
        return [
            { perm: "perm_read", label: _t("Read"), filterLabel: _t("Can read"), icon: "fa-eye" },
            { perm: "perm_write", label: _t("Write"), filterLabel: _t("Can write"), icon: "fa-pencil" },
            { perm: "perm_create", label: _t("Create"), filterLabel: _t("Can create"), icon: "fa-plus" },
            { perm: "perm_unlink", label: _t("Delete"), filterLabel: _t("Can delete"), icon: "fa-trash" },
        ];
    }

    togglePermFilter(perm) {
        const filters = this.state.permFilters;
        const index = filters.indexOf(perm);
        if (index === -1) {
            filters.push(perm);
        } else {
            filters.splice(index, 1);
        }
    }

    get filteredModels() {
        const normalize = (text) => unaccent(text || "", false);
        const search = normalize(this.state.modelSearch).trim();
        const permFilters = this.state.permFilters;
        return this.state.models.filter(
            (model) =>
                (!this.state.onlyAccessible || model.access) &&
                (!this.state.onlyWithoutRules || !model.from_rules) &&
                permFilters.every((perm) => model.perms && model.perms[perm]) &&
                (normalize(model.name).includes(search) || model.model.includes(search))
        );
    }

    get selectedUserLabel() {
        const user = this.selectedUser;
        return user ? `${user.name} (${user.login})` : "";
    }

    get userSources() {
        return [
            {
                options: (request) => this._getUserOptions(request),
                optionTemplate: "security_domain_audit.UserOption",
            },
        ];
    }

    _getUserOptions(request) {
        const normalize = (text) => unaccent(text || "", false);
        const terms = normalize(request).split(/\s+/).filter(Boolean);
        const toOption = (user, isRecent = false) => ({
            userId: user.id,
            label: user.name,
            login: user.login,
            isPortal: user.share,
            isRecent,
            isCurrent: user.id === this.state.selectedUserId,
        });
        if (!terms.length) {
            const recent = this._getRecentUserIds()
                .filter((id) => id !== this.state.selectedUserId)
                .map((id) => this.state.users.find((user) => user.id === id))
                .filter(Boolean);
            return [
                ...recent.map((user) => toOption(user, true)),
                ...this.state.users
                    .filter((user) => !recent.includes(user))
                    .map((user) => toOption(user)),
            ];
        }
        const options = this.state.users
            .filter((user) => {
                const text = normalize(`${user.name} ${user.login}`);
                return terms.every((term) => text.includes(term));
            })
            .map((user) => toOption(user));
        return options.length
            ? options
            : [{ label: _t("No users match the search"), unselectable: true }];
    }

    get selectedUser() {
        if (!this.state.selectedUserId) {
            return null;
        }
        return this.state.users.find((user) => user.id === this.state.selectedUserId) || null;
    }

    get auditCompanyNames() {
        return (
            (this.state.auditUser?.companies || []).map((company) => company.name).join(", ") ||
            "-"
        );
    }

    get selectedModelInfo() {
        if (!this.state.selectedModel) {
            return null;
        }
        return this.state.models.find((model) => model.model === this.state.selectedModel) || null;
    }

    modeLabel(mode) {
        const labels = {
            read: _t("Read"),
            write: _t("Write"),
            create: _t("Create"),
            unlink: _t("Delete"),
        };
        return labels[mode] || mode;
    }

    async _loadUsers() {
        const loadSequence = ++this.loadSequence;
        this.state.loading = true;
        let users = [];
        try {
            users = await this.orm.call(AUDIT_MODEL, "get_audit_users", []);
        } catch {
            this.notification.add(_t("Unable to load users for the security auditor."), {
                type: "danger",
            });
            if (loadSequence === this.loadSequence) {
                this.state.loading = false;
            }
            return;
        }
        this.state.users = users;
        if (loadSequence !== this.loadSequence) {
            return;
        }
        if (!users.length) {
            this.state.loading = false;
            return;
        }
        const savedSelection = this._getSavedSelection();
        const selectedUser = users.find((user) => user.id === savedSelection.userId);
        this.state.selectedUserId = selectedUser ? selectedUser.id : users[0].id;
        await this._loadUserPayload(this.state.selectedUserId);
    }

    async _loadUserPayload(userId) {
        const loadSequence = ++this.loadSequence;
        // Invalida cualquier detalle en curso del usuario anterior
        this.detailsSequence++;
        this.clearRecord();
        if (!userId) {
            this.state.loading = false;
            this.state.auditUser = null;
            this.state.companyIds = [];
            this.state.models = [];
            this.state.groupCount = 0;
            this.state.modelSearch = "";
            this.state.selectedModel = false;
            this.state.details = null;
            return;
        }
        this.state.loading = true;
        try {
            const payload = await this.orm.call(
                AUDIT_MODEL,
                "get_user_audit_payload",
                [userId]
            );
            if (loadSequence !== this.loadSequence) {
                return;
            }
            this.state.auditUser = payload.user || null;
            this.state.models = payload.models || [];
            this.state.groupCount = payload.group_count || 0;
            this.state.modelSearch = "";
            const savedSelection = this._getSavedSelection();
            const selectedModel =
                savedSelection.userId === userId &&
                this.state.models.some((model) => model.model === savedSelection.model)
                    ? savedSelection.model
                    : false;
            this.state.selectedModel = selectedModel;
            this.state.companyIds = this._getInitialCompanyIds(userId);
            this.state.details = null;
            this._saveSelection();
        } catch {
            if (loadSequence === this.loadSequence) {
                this.notification.add(_t("Unable to load security data for this user."), {
                    type: "danger",
                });
            }
        } finally {
            if (loadSequence === this.loadSequence) {
                this.state.loading = false;
            }
        }
        if (loadSequence === this.loadSequence && this.state.selectedModel) {
            await this._reloadDetails();
        }
    }

    async _reloadDetails() {
        if (!this.state.selectedUserId || !this.state.selectedModel) {
            this.state.details = null;
            return;
        }
        const detailsSequence = ++this.detailsSequence;
        this.state.loading = true;
        try {
            const details = await this.orm.call(AUDIT_MODEL, "get_model_details", [
                this.state.selectedUserId,
                this.state.selectedModel,
                [...this.state.companyIds],
            ]);
            if (detailsSequence === this.detailsSequence) {
                this.state.details = details;
            }
        } catch {
            if (detailsSequence === this.detailsSequence) {
                this.notification.add(_t("Unable to load model details."), {
                    type: "danger",
                });
            }
        } finally {
            if (detailsSequence === this.detailsSequence) {
                this.state.loading = false;
            }
        }
    }

    _getInitialCompanyIds(userId) {
        const user = this.state.auditUser;
        const allowedIds = (user?.companies || []).map((company) => company.id);
        const saved = this._getSavedSelection();
        const savedIds =
            saved.userId === userId
                ? (saved.companyIds || []).filter((id) => allowedIds.includes(id))
                : [];
        if (savedIds.length) {
            return savedIds;
        }
        return user?.active_company ? [user.active_company.id] : [];
    }

    isOnlyCompany(companyId) {
        return this.state.companyIds.length === 1 && this.state.companyIds[0] === companyId;
    }

    async onCompanyToggle(companyId) {
        if (this.isOnlyCompany(companyId)) {
            return;
        }
        this.state.companyIds = this.state.companyIds.includes(companyId)
            ? this.state.companyIds.filter((id) => id !== companyId)
            : [...this.state.companyIds, companyId];
        this.state.details = null;
        this._saveSelection();
        await Promise.all([this._reloadDetails(), this._checkRecord()]);
    }

    get recordSources() {
        return [
            {
                placeholder: _t("Searching..."),
                options: (request) => this._searchRecords(request),
            },
        ];
    }

    async _searchRecords(request) {
        let records = [];
        try {
            records = await this.orm.call(AUDIT_MODEL, "search_records", [
                this.state.selectedModel,
                request,
            ]);
        } catch {
            return [{ label: _t("This model cannot be searched"), unselectable: true }];
        }
        return records.length
            ? records.map(({ id, name }) => ({ recordId: id, label: name }))
            : [{ label: _t("No records match the search"), unselectable: true }];
    }

    async onRecordSelect(option) {
        this.state.record = { id: option.recordId, name: option.label };
        // El nombre puede coincidir con el anterior: se fuerza a repintarlo
        this.state.recordInputKey++;
        await this._checkRecord();
    }

    onRecordInputBlur({ inputValue }) {
        if (inputValue !== (this.state.record?.name || "")) {
            this.state.recordInputKey++;
        }
    }

    clearRecord() {
        this.recordSequence++;
        this.state.record = null;
        this.state.recordCheck = null;
        this.state.recordLoading = false;
        this.state.recordInputKey++;
    }

    async _checkRecord() {
        if (!this.state.record) {
            return;
        }
        const recordSequence = ++this.recordSequence;
        this.state.recordCheck = null;
        this.state.recordLoading = true;
        try {
            const result = await this.orm.call(AUDIT_MODEL, "check_record", [
                this.state.selectedUserId,
                this.state.selectedModel,
                this.state.record.id,
                [...this.state.companyIds],
            ]);
            if (recordSequence === this.recordSequence) {
                this.state.recordCheck = result;
            }
        } catch {
            if (recordSequence === this.recordSequence) {
                this.notification.add(_t("Unable to check the record."), {
                    type: "danger",
                });
            }
        } finally {
            if (recordSequence === this.recordSequence) {
                this.state.recordLoading = false;
            }
        }
    }

    get recordTiles() {
        const { modes } = this.state.recordCheck;
        return [
            { mode: "read", label: _t("Read"), icon: "fa-eye" },
            { mode: "write", label: _t("Write"), icon: "fa-pencil" },
            { mode: "unlink", label: _t("Delete"), icon: "fa-trash" },
        ].map((tile) => ({
            ...tile,
            allowed: modes[tile.mode].allowed,
            reasons: modes[tile.mode].reasons.map((reason) => this._reasonLabel(reason)),
        }));
    }

    _reasonLabel({ code, rules }) {
        const names = rules.join(", ");
        const labels = {
            no_access: _t("Lacks this permission on the model"),
            rule_error: sprintf(_t("Failing rule: %s"), names),
            global_rule: sprintf(_t("Blocked by the global rule: %s"), names),
            group_rules: sprintf(
                _t("Does not match any of their groups' rules: %s"),
                names
            ),
            custom_code: _t("Matches the rules: blocked by the model's own code"),
            partial_read: _t(
                "Even so, the model's code lets them read part of the data"
            ),
            hidden_in_search: _t(
                "Can open it, but the model's code hides it in searches"
            ),
        };
        return labels[code] || code;
    }

    /** Reglas de los tres modos agrupadas, con su resultado en cada uno. */
    get recordRules() {
        const rulesByKey = {};
        for (const mode of ["read", "write", "unlink"]) {
            for (const rule of this.state.recordCheck.modes[mode].rules) {
                const key = `${rule.inherited_from || ""}-${rule.id}`;
                rulesByKey[key] = rulesByKey[key] || { ...rule, key, results: {} };
                rulesByKey[key].results[mode] = rule.error ? "error" : rule.matches;
            }
        }
        return Object.values(rulesByKey);
    }

    ruleResult(result) {
        if (result === undefined) {
            return { icon: "", css: "text-muted", label: _t("Not applicable") };
        }
        if (result === "error") {
            return { icon: "fa-exclamation-triangle", css: "text-danger", label: _t("Error") };
        }
        return result
            ? { icon: "fa-check", css: "text-success", label: _t("Matches") }
            : { icon: "fa-times", css: "text-danger", label: _t("Does not match") };
    }

    countLabel(count) {
        const labels = {
            ok: count.value === 1 ? _t("1 record") : sprintf(_t("%s records"), count.value),
            limit: sprintf(_t("More than %s records"), count.value),
            too_many: _t("Too many records to count"),
            no_read: _t("The user has no read access"),
            rule_error: _t("Not computable: some rules fail"),
            error: _t("Error while counting (see the server log)"),
        };
        return labels[count.status] || "";
    }

    canOpenCount(count) {
        return ["ok", "limit", "too_many"].includes(count.status);
    }

    async onUserSelect(userId) {
        if (!userId || userId === this.state.selectedUserId) {
            return;
        }
        this.state.details = null;
        this.state.auditUser = null;
        this.state.companyIds = [];
        this.state.models = [];
        this.state.groupCount = 0;
        this.state.modelSearch = "";
        this.state.selectedModel = false;
        this.state.selectedUserId = userId;
        this._saveSelection();
        await this._loadUserPayload(userId);
    }

    async onUserOptionSelect(option) {
        if (option.userId === this.state.selectedUserId) {
            this._resetUserInput();
            return;
        }
        this._saveRecentUsers(option.userId, this.state.selectedUserId);
        await this.onUserSelect(option.userId);
    }

    onUserInputBlur({ inputValue }) {
        if (inputValue !== this.selectedUserLabel) {
            this._resetUserInput();
        }
    }

    _resetUserInput() {
        // AutoComplete no recupera su valor si se deja vacío: se vuelve a montar
        this.state.userInputKey++;
    }

    _getRecentUserIds() {
        try {
            const ids = JSON.parse(localStorage.getItem(RECENT_USERS_STORAGE_KEY));
            return Array.isArray(ids) ? ids : [];
        } catch {
            return [];
        }
    }

    _saveRecentUsers(...userIds) {
        const ids = [...new Set([...userIds, ...this._getRecentUserIds()])].filter(Boolean);
        // Uno más del máximo: el usuario en pantalla no se muestra como reciente
        localStorage.setItem(
            RECENT_USERS_STORAGE_KEY,
            JSON.stringify(ids.slice(0, MAX_RECENT_USERS + 1))
        );
    }

    async onModelSelect(modelName) {
        if (!modelName || modelName === this.state.selectedModel) {
            return;
        }
        this.state.details = null;
        this.clearRecord();
        this.state.selectedModel = modelName;
        this._saveSelection();
        await this._reloadDetails();
    }

    async reloadAudit() {
        this._saveSelection();
        await this._loadUsers();
    }

    _getSavedSelection() {
        try {
            return JSON.parse(sessionStorage.getItem(SELECTION_STORAGE_KEY)) || {};
        } catch {
            return {};
        }
    }

    _saveSelection() {
        sessionStorage.setItem(
            SELECTION_STORAGE_KEY,
            JSON.stringify({
                userId: this.state.selectedUserId || false,
                model: this.state.selectedModel || false,
                companyIds: this.state.companyIds,
            })
        );
    }

    async openSelectedUser() {
        if (!this.selectedUser) {
            return;
        }
        try {
            const [userFormView] = await this.orm.searchRead(
                "ir.model.data",
                [["module", "=", "base"], ["name", "=", "view_users_form"]],
                ["res_id"],
                { limit: 1 }
            );
            if (!userFormView) {
                throw new Error("The standard user form view could not be found.");
            }
            const viewId = userFormView.res_id;
            await this.action.doAction({
                type: "ir.actions.act_window",
                name: _t("Users"),
                res_model: "res.users",
                view_mode: "form",
                view_id: viewId,
                views: [[viewId, "form"]],
                res_id: this.selectedUser.id,
                target: "new",
                context: {
                    search_default_filter_no_share: 1,
                    show_user_group_warning: true,
                },
            });
        } catch {
            this.notification.add(_t("Unable to open the user permissions view."), {
                type: "danger",
            });
        }
    }

    openSelectedModel() {
        if (!this.selectedModelInfo) {
            return;
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            name: sprintf(_t("Model: %s"), this.selectedModelInfo.name),
            res_model: "ir.model",
            res_id: this.selectedModelInfo.id,
            views: [[false, "form"]],
            target: "new",
        });
    }

    openGroupPopup(groupId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "res.groups",
            res_id: groupId,
            views: [[false, "form"]],
            target: "new",
        });
    }

    openRulePopup(ruleId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "ir.rule",
            res_id: ruleId,
            views: [[false, "form"]],
            target: "new",
        });
    }

    openMenuPopup(menuId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "ir.ui.menu",
            res_id: menuId,
            views: [[false, "form"]],
            target: "new",
        });
    }

    openCompanyPopup(companyId) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "res.company",
            res_id: companyId,
            views: [[false, "form"]],
            target: "new",
        });
    }

    openAllowedCompanies() {
        const companies = this.state.auditUser?.companies || [];
        if (!companies.length) {
            return;
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            name: _t("Allowed companies"),
            res_model: "res.company",
            views: [[false, "list"], [false, "form"]],
            target: "new",
            domain: [["id", "in", companies.map((company) => company.id)]],
        });
    }

    openDomainRecords(domain, label) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: sprintf(_t("Records - %s (seen with your permissions)"), label),
            res_model: this.state.selectedModel,
            views: [[false, "list"], [false, "form"]],
            target: "new",
            domain: domain || [],
        });
    }
}

registry.category("actions").add("security_domain_audit_client_tag", SecurityDomainAudit);
