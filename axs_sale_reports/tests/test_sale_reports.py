import io
from datetime import datetime, timedelta

from odoo import fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install', 'axs_sale_reports')
class TestSaleReports(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.company = env.company
        cls.now = fields.Datetime.now().replace(microsecond=0)
        Users = env['res.users'].with_context(no_reset_password=True)
        groups = 'group_ids' if 'group_ids' in Users._fields else 'groups_id'
        cls.rep_own = Users.create({'name': 'AXS Rep Own', 'login': 'axs_rep_own', 'email': 'own@example.com',
                                    groups: [(6, 0, env.ref('sales_team.group_sale_salesman').ids)]})
        cls.rep_all = Users.create({'name': 'AXS Rep All', 'login': 'axs_rep_all', 'email': 'all@example.com',
                                    groups: [(6, 0, env.ref('sales_team.group_sale_salesman_all_leads').ids)]})
        cls.team = env['crm.team'].create({'name': 'AXS Team'})
        cls.cat_a = env['product.category'].create({'name': 'AXS Cat A'})
        cls.cat_a_child = env['product.category'].create({'name': 'AXS Cat A1', 'parent_id': cls.cat_a.id})
        cls.cat_b = env['product.category'].create({'name': 'AXS Cat B'})
        Product = env['product.product']
        cls.p1 = Product.create({'name': 'AXS Chair', 'type': 'consu', 'categ_id': cls.cat_a.id,
                                 'standard_price': 40.0, 'list_price': 100.0})
        cls.p2 = Product.create({'name': 'AXS Lamp', 'type': 'consu', 'categ_id': cls.cat_a_child.id,
                                 'standard_price': 5.0, 'list_price': 20.0})
        cls.p3 = Product.create({'name': 'AXS Desk', 'type': 'consu', 'categ_id': cls.cat_b.id,
                                 'standard_price': 300.0, 'list_price': 250.0})
        cls.tax = env['account.tax'].create({'name': 'AXS VAT 10', 'amount': 10.0, 'type_tax_use': 'sale',
                                             'company_id': cls.company.id})
        Partner = env['res.partner']
        cls.c1 = Partner.create({'name': 'AXS Customer One'})
        cls.c2 = Partner.create({'name': 'AXS Customer Two'})
        cls.c3 = Partner.create({'name': 'AXS Customer Three'})
        cls.tax_field = 'tax_ids' if 'tax_ids' in env['sale.order.line']._fields else 'tax_id'
        # current period (last 5 days)
        cls.o1 = cls._order(cls.c1, cls.rep_own, [(cls.p1, 2, 100.0), (cls.p2, 5, 20.0)], days_ago=1)
        cls.o2 = cls._order(cls.c2, cls.rep_all, [(cls.p1, 1, 100.0), (cls.p3, 1, 250.0)], days_ago=2)
        cls.o3 = cls._order(cls.c1, cls.rep_all, [(cls.p2, 10, 20.0)], days_ago=3, confirm=False)
        # previous period (40 days ago)
        cls.o4 = cls._order(cls.c3, cls.rep_all, [(cls.p3, 3, 250.0)], days_ago=40)
        cls.o5 = cls._order(cls.c1, cls.rep_own, [(cls.p1, 1, 100.0)], days_ago=40)
        cls.start = cls.now - timedelta(days=5)
        cls.end = cls.now + timedelta(hours=1)

    @classmethod
    def _order(cls, partner, user, lines, days_ago, confirm=True):
        order = cls.env['sale.order'].create({
            'partner_id': partner.id, 'user_id': user.id, 'team_id': cls.team.id, 'company_id': cls.company.id,
            'order_line': [(0, 0, {'product_id': product.id, 'product_uom_qty': qty, 'price_unit': price,
                                   cls.tax_field: [(6, 0, cls.tax.ids)]}) for product, qty, price in lines]})
        if confirm:
            order.action_confirm()
        order.date_order = cls.now - timedelta(days=days_ago)
        return order

    def _invoice(self, order, pay=None):
        for line in order.order_line:
            line.qty_delivered = line.product_uom_qty
        invoice = order._create_invoices()
        invoice.invoice_date = fields.Date.context_today(invoice)
        invoice.action_post()
        if pay:
            journal = self.env['account.journal'].search([('type', '=', 'bank'),
                                                          ('company_id', '=', self.company.id)], limit=1)
            self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=invoice.ids).create(
                {'amount': pay, 'journal_id': journal.id})._create_payments()
        return invoice

    def _wizard(self, report_type, user=None, **values):
        data = {'report_type': report_type, 'period': 'custom', 'date_from': self.start, 'date_to': self.end,
                'team_ids': [(6, 0, self.team.ids)]}
        data.update(values)
        Wizard = self.env['axs.sale.report.wizard']
        if user:
            Wizard = Wizard.with_user(user)
        return Wizard.create(data)

    def _rows(self, data, index=0):
        return [[cell['v'] for cell in row['cells']] for row in data['sections'][index]['rows']]

    def _row(self, data, label, index=0):
        return next(row for row in self._rows(data, index) if row[0] == label or row[1] == label)

    # ---------------------------------------------------------------- reports
    def test_details(self):
        self._invoice(self.o1, pay=100.0)
        data = self._wizard('details')._axs_data()
        chair = self._row(data, 'AXS Chair')
        self.assertEqual(chair[2:], [3.0, 300.0, 330.0])
        taxes = self._rows(data, 1)
        self.assertEqual(taxes, [['AXS VAT 10', 650.0, 65.0]])
        payments = self._rows(data, 2)
        self.assertEqual(len(payments), 1)
        self.assertAlmostEqual(payments[0][1], 100.0)
        self.assertIn(('Orders', 2), data['summary'])
        self.assertTrue(data['sections'][0]['total'])

    def test_day_wise(self):
        data = self._wizard('day_wise')._axs_data()
        lamp = self._row(data, 'AXS Lamp')
        weekday = (self.env['axs.sale.report.wizard']._axs_local_date(self.o1.date_order)).weekday()
        self.assertEqual(lamp[1 + weekday], 5.0)
        self.assertEqual(lamp[8], 5.0)
        self.assertEqual(lamp[9], 100.0)
        dates = self._wizard('day_wise', day_columns='date')._axs_data()
        self.assertEqual(len(dates['sections'][0]['columns']), 1 + 6 + 2)
        with self.assertRaises(UserError):
            self._wizard('day_wise', day_columns='date', date_from=self.now - timedelta(days=60))._axs_data()

    def test_salesperson(self):
        self._invoice(self.o2, pay=100.0)
        data = self._wizard('salesperson')._axs_data()
        titles = [s['title'] for s in data['sections']]
        self.assertEqual(titles, ['AXS Rep All', 'AXS Rep Own'])
        row = self._rows(data, 0)[0]
        self.assertEqual(row[:3], ['AXS Customer Two', 1, 385.0])
        self.assertAlmostEqual(row[3], 385.0)
        self.assertAlmostEqual(row[4], 100.0)
        self.assertAlmostEqual(row[5], 285.0)

    def test_invoice_payment(self):
        invoice = self._invoice(self.o1, pay=50.0)
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date, 'ref': 'refund'}])
        refund.action_post()
        data = self._wizard('invoice_payment', team_ids=[], partner_ids=[(6, 0, self.c1.ids)])._axs_data()
        numbers = {row[0]: row for row in self._rows(data)}
        self.assertEqual(numbers[invoice.name][7], invoice.amount_residual_signed)
        self.assertAlmostEqual(numbers[invoice.name][6], 50.0)
        css = {row['cells'][0]['v']: row['css'] for row in data['sections'][0]['rows']}
        self.assertEqual(css[refund.name], 'refund')
        self.assertAlmostEqual(sum(r[1] for r in self._rows(data, 1)), 50.0)
        # depending on the version the credit note is matched with the invoice or not: follow the real states
        for state, accepted in (('paid', ('paid', 'in_payment')), ('partial', ('partial',)),
                                ('not_paid', ('not_paid',))):
            expected = sorted(m.name for m in invoice | refund if m.payment_state in accepted)
            rows = self._rows(self._wizard('invoice_payment', team_ids=[], payment_state=state,
                                                     partner_ids=[(6, 0, self.c1.ids)])._axs_data())
            self.assertEqual(sorted(r[0] for r in rows), expected, state)

    def test_top_customers(self):
        data = self._wizard('top_customers')._axs_data()
        rows = self._rows(data)
        self.assertEqual([r[1] for r in rows], ['AXS Customer Two', 'AXS Customer One'])
        self.assertEqual(rows[0][3], 350.0)
        self.assertTrue(data['sections'][0]['bars'])
        top1 = self._wizard('top_customers', top_count=1)._axs_data()
        self.assertEqual(len(self._rows(top1)), 1)
        compare = self._wizard('top_customers', mode='compare', compare_with='custom',
                               compare_from=self.now - timedelta(days=45),
                               compare_to=self.now - timedelta(days=35))._axs_data()
        status = {r[1]: r[6] for r in self._rows(compare)}
        self.assertEqual(status['AXS Customer Two'], 'New')
        self.assertEqual(status['AXS Customer Three'], 'Lost')
        self.assertEqual(status['AXS Customer One'], '')

    def test_top_products(self):
        data = self._wizard('top_products')._axs_data()
        self.assertEqual(self._rows(data)[0][1:3], ['AXS Lamp', 5.0])
        data = self._wizard('top_products', min_qty=2)._axs_data()
        self.assertEqual([r[1] for r in self._rows(data)], ['AXS Lamp', 'AXS Chair'])
        compare = self._wizard('top_products', mode='compare', compare_with='custom',
                               compare_from=self.now - timedelta(days=45),
                               compare_to=self.now - timedelta(days=35))._axs_data()
        status = {r[1]: r[6] for r in self._rows(compare)}
        self.assertEqual(status['AXS Lamp'], 'New')
        wizard = self._wizard('top_products', mode='compare')
        wizard._onchange_compare()
        self.assertEqual(wizard.compare_to, wizard.date_from - timedelta(seconds=1))
        Wizard = self.env['axs.sale.report.wizard']
        start, end = Wizard._axs_period_bounds('this_month')
        month = self._wizard('top_products', mode='compare', period='this_month', date_from=start, date_to=end)
        month._onchange_compare()
        last_start, last_end = Wizard._axs_period_bounds('last_month')
        self.assertEqual((month.compare_from, month.compare_to), (last_start, last_end))

    def test_customer_analysis_and_states(self):
        data = self._wizard('customer_analysis')._axs_data()
        self.assertEqual([s['title'] for s in data['sections']], ['AXS Customer One', 'AXS Customer Two'])
        self.assertEqual(len(data['sections'][0]['rows']), 1)
        quotes = self._wizard('customer_analysis', order_state='draft')._axs_data()
        self.assertEqual(self._rows(quotes)[0][0], self.o3.name)
        everything = self._wizard('customer_analysis', order_state='all')._axs_data()
        self.assertEqual(len(everything['sections'][0]['rows']), 2)
        self.o2.action_lock() if hasattr(self.o2, 'action_lock') else self.o2.action_done()
        locked = self._wizard('customer_analysis', order_state='locked')._axs_data()
        self.assertEqual([s['title'] for s in locked['sections']], ['AXS Customer Two'])
        not_locked = self._wizard('customer_analysis', order_state='sale')._axs_data()
        self.assertEqual([s['title'] for s in not_locked['sections']], ['AXS Customer One'])
        products = self._wizard('customer_analysis', analysis_base='products')._axs_data()
        self.assertEqual(self._row(products, 'AXS Lamp')[2:5], [5.0, 20.0, 100.0])

    def test_profit(self):
        data = self._wizard('profit')._axs_data()
        desk = self._row(data, 'AXS Desk')
        self.assertEqual(desk[1:4], [1.0, 250.0, 300.0])
        self.assertEqual(desk[4], -50.0)
        css = {row['cells'][0]['v']: row['css'] for row in data['sections'][0]['rows']}
        self.assertEqual(css['AXS Desk'], 'loss')
        total = data['sections'][0]['total']
        self.assertEqual(total[2]['v'], 650.0)
        self.assertIn('%', total[5]['t'])
        both = self._wizard('profit', profit_group='both')._axs_data()
        self.assertEqual(len(both['sections']), 2)
        customers = self._wizard('profit', profit_group='customer')._axs_data()
        self.assertEqual(self._row(customers, 'AXS Customer One')[2], 300.0)

    def test_invoice_summary(self):
        paid = self._invoice(self.o1, pay=330.0)
        open_invoice = self._invoice(self.o2)
        both = [r[0] for r in self._rows(self._wizard('invoice_summary')._axs_data())]
        self.assertEqual(set(both), {paid.name, open_invoice.name})
        only_open = [r[0] for r in self._rows(self._wizard('invoice_summary', invoice_state='open')._axs_data())]
        self.assertEqual(only_open, [open_invoice.name])
        only_paid = [r[0] for r in self._rows(self._wizard('invoice_summary', invoice_state='paid')._axs_data())]
        self.assertEqual(only_paid, [paid.name])
        grouped = self._wizard('invoice_summary', group_by_customer=True)._axs_data()
        self.assertEqual([s['title'] for s in grouped['sections']], ['AXS Customer One', 'AXS Customer Two'])

    def test_indent_and_category(self):
        self.o1.order_line.filtered(lambda l: l.product_id == self.p2).qty_delivered = 2
        data = self._wizard('indent', categ_ids=[(6, 0, self.cat_a.ids)])._axs_data()
        lamp = self._row(data, 'AXS Lamp')
        self.assertEqual(lamp[3:6], [5.0, 2.0, 3.0])
        self.assertNotIn('AXS Desk', [r[0] for s in range(len(data['sections'])) for r in self._rows(data, s)])
        category = self._wizard('category')._axs_data()
        titles = [s['title'] for s in category['sections']]
        self.assertIn('AXS Cat B', titles)
        desk = self._row(category, 'AXS Desk', titles.index('AXS Cat B'))
        self.assertEqual(desk[2:], [1.0, 250.0, 250.0, 25.0, 275.0])

    # ---------------------------------------------------------------- security, outputs, options
    def test_own_documents_only(self):
        wizard = self._wizard('customer_analysis', user=self.rep_own, team_ids=[])
        self.assertFalse(wizard.can_see_all)
        data = wizard._axs_data()
        self.assertEqual([s['title'] for s in data['sections']], ['AXS Customer One'])
        self.assertEqual(self._rows(data)[0][0], self.o1.name)
        wizard = self._wizard('customer_analysis', user=self.rep_own, team_ids=[],
                              user_ids=[(6, 0, self.rep_all.ids)])
        self.assertEqual(self._rows(wizard._axs_data())[0][0], self.o1.name)  # the choice is ignored
        all_wizard = self._wizard('customer_analysis', user=self.rep_all)
        self.assertTrue(all_wizard.can_see_all)
        self.assertEqual(len(all_wizard._axs_data()['sections']), 2)

    def test_outputs(self):
        import openpyxl
        wizard = self._wizard('category')
        action = wizard.action_preview()
        self.assertEqual(action['res_id'], wizard.id)
        self.assertIn('AXS Desk', str(wizard.preview_html))
        xlsx = wizard.action_xlsx()
        attachment = self.env['ir.attachment'].browse(int(xlsx['url'].split('/')[3].split('?')[0]))
        sheet = openpyxl.load_workbook(io.BytesIO(attachment.raw)).active
        values = [cell.value for row in sheet.iter_rows() for cell in row if cell.value]
        self.assertIn('Sales by Category', values)
        self.assertIn('AXS Desk', values)
        Report = self.env['ir.actions.report']
        try:
            html = Report._render_qweb_html('axs_sale_reports.report_sale_reports', wizard.ids)[0]
        except TypeError:  # Odoo 16
            html = self.env.ref('axs_sale_reports.action_report_sale_reports')._render_qweb_html(wizard.ids)[0]
        html = html.decode() if isinstance(html, bytes) else html
        self.assertIn('Sales by Category', html)
        self.assertIn('AXS Lamp', html)
        for report_type, _label in self.env['axs.sale.report.wizard']._fields['report_type'].selection:
            empty = self._wizard(report_type, date_from=self.now - timedelta(days=900),
                                 date_to=self.now - timedelta(days=899))
            empty.action_preview()
            self.assertTrue(empty.preview_html)
            self.assertTrue(empty._axs_xlsx(empty._axs_data()))

    def test_display_limit(self):
        from odoo.addons.axs_sale_reports.models import sale_report_wizard
        wizard = self._wizard('customer_analysis')
        limit = sale_report_wizard.DISPLAY_LIMIT
        try:
            sale_report_wizard.DISPLAY_LIMIT = 1
            data = wizard._axs_display_data()
        finally:
            sale_report_wizard.DISPLAY_LIMIT = limit
        self.assertEqual(sum(len(s['rows']) for s in data['sections']), 1)
        self.assertIn('Showing the first 1 of 2 rows', data['truncated'])
        self.assertEqual(sum(len(s['rows']) for s in wizard._axs_data()['sections']), 2)

    def test_periods_and_checks(self):
        Wizard = self.env['axs.sale.report.wizard']
        start, end = Wizard._axs_period_bounds('this_month')
        self.assertLess(start, end)
        self.assertEqual(Wizard._axs_local_date(start).day, 1)
        start, end = Wizard._axs_period_bounds('last_quarter')
        self.assertIn(Wizard._axs_local_date(start).month, (1, 4, 7, 10))
        defaults = Wizard.default_get(['date_from', 'date_to', 'period'])
        self.assertEqual(defaults['period'], 'this_month')
        with self.assertRaises(ValidationError):
            self._wizard('details', date_from=self.end, date_to=self.start)
        wizard = self._wizard('details')
        wizard.period = 'last_year'
        wizard._onchange_period()
        self.assertEqual(Wizard._axs_local_date(wizard.date_from).month, 1)
        year = wizard._axs_local_date(wizard.date_from).year
        self.assertEqual(wizard._axs_local_date(wizard.date_to), datetime(year, 12, 31).date())
