from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    pdf_debug_mode = fields.Boolean(string='PDF Debug Mode', default=False)

    @property
    def SELF_READABLE_FIELDS(self):
        return super().SELF_READABLE_FIELDS + ['pdf_debug_mode']

    @property
    def SELF_WRITEABLE_FIELDS(self):
        return super().SELF_WRITEABLE_FIELDS + ['pdf_debug_mode']
