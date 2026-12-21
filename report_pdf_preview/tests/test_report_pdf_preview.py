from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestReportPdfPreview(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user = cls.env['res.users'].create({
            'name': 'PDF Preview User',
            'login': 'pdf_preview_user',
            'password': 'pdf_preview_user',
            'groups_id': [(6, 0, [cls.env.ref('base.group_user').id])],
        })

    def test_user_can_write_own_flag(self):
        """An internal user without admin rights can toggle the flag."""
        self.user.with_user(self.user).write({'pdf_debug_mode': True})
        self.assertTrue(self.user.pdf_debug_mode)

    def test_session_info_exposes_flag(self):
        self.user.pdf_debug_mode = True
        self.authenticate('pdf_preview_user', 'pdf_preview_user')
        info = self.make_jsonrpc_request('/web/session/get_session_info', {})
        self.assertIs(info['pdf_debug_mode'], True)
