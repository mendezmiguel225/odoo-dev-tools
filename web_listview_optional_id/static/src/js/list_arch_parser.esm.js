import {ListArchParser} from "@web/views/list/list_arch_parser";
import {patch} from "@web/core/utils/patch";

patch(ListArchParser.prototype, {
    /**
     * In debug mode, add the record id to the arch as a hidden optional column,
     * so that it is loaded, rendered and sorted like any other field.
     */
    parse(xmlDoc, models, modelName) {
        if (
            odoo.debug &&
            models[modelName].fields.id &&
            !xmlDoc.querySelector(':scope > field[name="id"]')
        ) {
            const idNode = xmlDoc.ownerDocument.createElement("field");
            idNode.setAttribute("name", "id");
            idNode.setAttribute("optional", "hide");
            // Avoid thousands separators: 12345 instead of 12.345
            idNode.setAttribute("options", "{'enable_formatting': False}");
            xmlDoc.prepend(idNode);
        }
        return super.parse(...arguments);
    },
});
