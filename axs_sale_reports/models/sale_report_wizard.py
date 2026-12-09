import io
from datetime import date, datetime, time, timedelta

import pytz
from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_date, format_datetime

REPORTS = [
    ('day_wise', 'Day-Wise Product Sales'),
    ('details', 'Sales Details'),
    ('salesperson', 'Sales by Salesperson'),
    ('invoice_payment', 'Invoice Payments'),
    ('top_customers', 'Top Customers'),
    ('top_products', 'Top Selling Products'),
    ('customer_analysis', 'Customer Sales Analysis'),
    ('profit', 'Sales Product Profit'),
    ('invoice_summary', 'Sales Invoice Summary'),
    ('indent', 'Product Sales Indent'),
    ('category', 'Sales by Category'),
]
INVOICE_REPORTS = ('invoice_payment', 'invoice_summary')
DISPLAY_LIMIT = 5000  # rows shown on screen and in the PDF; the Excel file has them all
ORDER_STATES = [('confirmed', 'Confirmed orders'), ('all', 'All except cancelled'), ('draft', 'Quotations'),
                ('sent', 'Quotations sent'), ('sale', 'Sales orders (not locked)'), ('locked', 'Locked')]
PERIODS = [('today', 'Today'), ('yesterday', 'Yesterday'), ('this_week', 'This week'), ('last_week', 'Last week'),
           ('this_month', 'This month'), ('last_month', 'Last month'), ('this_quarter', 'This quarter'),
           ('last_quarter', 'Last quarter'), ('this_year', 'This year'), ('last_year', 'Last year'),
           ('custom', 'Custom')]


class AxsSaleReportWizard(models.TransientModel):
    _name = 'axs.sale.report.wizard'
    _description = 'Sales Report'
    _rec_name = 'name'

    name = fields.Char(compute='_compute_name')
    report_type = fields.Selection(REPORTS, string='Report', required=True, default='details')
    period = fields.Selection(PERIODS, default='this_month', required=True)
    date_from = fields.Datetime(string='From', required=True)
    date_to = fields.Datetime(string='To', required=True)
    company_ids = fields.Many2many('res.company', string='Companies', default=lambda self: self.env.company,
                                   required=True)
    currency_id = fields.Many2one('res.currency', compute='_compute_currency_id')
    team_ids = fields.Many2many('crm.team', string='Sales Teams')
    user_ids = fields.Many2many('res.users', string='Salespersons', domain=[('share', '=', False)])
    can_see_all = fields.Boolean(compute='_compute_can_see_all')
    partner_ids = fields.Many2many('res.partner', string='Customers')
    categ_ids = fields.Many2many('product.category', string='Product Categories')
    product_ids = fields.Many2many('product.product', string='Products')
    order_state = fields.Selection(ORDER_STATES, string='Order Status', default='confirmed', required=True)
    invoice_state = fields.Selection([('both', 'Open and paid'), ('open', 'Open'), ('paid', 'Paid')],
                                     string='Invoice Status', default='both', required=True)
    payment_state = fields.Selection([('all', 'All'), ('not_paid', 'Not paid'), ('partial', 'Partially paid'),
                                      ('paid', 'Paid'), ('reversed', 'Reversed')],
                                     string='Payment Status', default='all', required=True)
    include_bills = fields.Boolean(string='Include Vendor Bills',
                                   help='Also list vendor bills and refunds, shown separately.')
    mode = fields.Selection([('basic', 'Basic'), ('compare', 'Compare two periods')], string='Report Mode',
                            default='basic', required=True)
    compare_with = fields.Selection([('previous', 'Previous period'), ('last_year', 'Same period last year'),
                                     ('custom', 'Custom')], default='previous', required=True)
    compare_from = fields.Datetime(string='Compare From')
    compare_to = fields.Datetime(string='Compare To')
    top_count = fields.Integer(string='Number of Items', default=10)
    min_amount = fields.Float(string='Minimum Amount', help='Only show customers or products above this amount.')
    min_qty = fields.Float(string='Minimum Quantity', help='Only show products sold above this quantity.')
    analysis_base = fields.Selection([('orders', 'Sales orders'), ('products', 'Products')], string='Based On',
                                     default='orders', required=True)
    profit_group = fields.Selection([('customer', 'Customers'), ('product', 'Products'),
                                     ('both', 'Customers and products')], string='Group By', default='product',
                                    required=True)
    day_columns = fields.Selection([('weekday', 'Days of the week'), ('date', 'Each date (up to 31 days)')],
                                   string='Columns', default='weekday', required=True)
    group_by_customer = fields.Boolean(string='Group by Customer')
    preview_html = fields.Html(string='Preview', sanitize=False, readonly=True)

    # ---------------------------------------------------------------- defaults and periods
    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if 'date_from' in fields_list or 'date_to' in fields_list:
            start, end = self._axs_period_bounds(values.get('period') or 'this_month')
            values.setdefault('date_from', start)
            values.setdefault('date_to', end)
        return values

    def _axs_tz(self):
        return pytz.timezone(self.env.user.tz or self.env.context.get('tz') or 'UTC')

    def _axs_utc(self, day, end=False):
        """Start (or end) of a local day, as naive UTC."""
        moment = datetime.combine(day, time.max.replace(microsecond=0) if end else time.min)
        return self._axs_tz().localize(moment).astimezone(pytz.UTC).replace(tzinfo=None)

    def _axs_local_date(self, moment):
        return pytz.UTC.localize(moment).astimezone(self._axs_tz()).date()

    @api.model
    def _axs_period_bounds(self, period):
        today = fields.Date.context_today(self)
        start = end = today
        if period == 'yesterday':
            start = end = today - timedelta(days=1)
        elif period in ('this_week', 'last_week'):
            start = today - timedelta(days=today.weekday())
            if period == 'last_week':
                start -= timedelta(days=7)
            end = start + timedelta(days=6)
        elif period in ('this_month', 'last_month'):
            start = today.replace(day=1)
            if period == 'last_month':
                start -= relativedelta(months=1)
            end = start + relativedelta(months=1, days=-1)
        elif period in ('this_quarter', 'last_quarter'):
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            if period == 'last_quarter':
                start -= relativedelta(months=3)
            end = start + relativedelta(months=3, days=-1)
        elif period in ('this_year', 'last_year'):
            start = date(today.year - (period == 'last_year'), 1, 1)
            end = date(start.year, 12, 31)
        return self._axs_utc(start), self._axs_utc(end, end=True)

    @api.onchange('period')
    def _onchange_period(self):
        if self.period and self.period != 'custom':
            self.date_from, self.date_to = self._axs_period_bounds(self.period)

    @api.onchange('date_from', 'date_to', 'compare_with', 'mode')
    def _onchange_compare(self):
        if self.mode == 'compare' and self.compare_with != 'custom' and self.date_from and self.date_to:
            self.compare_from, self.compare_to = self._axs_compare_bounds()

    def _axs_compare_bounds(self):
        if self.compare_with == 'custom' and self.compare_from and self.compare_to:
            return self.compare_from, self.compare_to
        if self.compare_with == 'last_year':
            return self.date_from - relativedelta(years=1), self.date_to - relativedelta(years=1)
        # calendar periods compare with the previous calendar period (last month, last quarter...)
        shift = {'today': relativedelta(days=1), 'yesterday': relativedelta(days=1),
                 'this_week': relativedelta(weeks=1), 'last_week': relativedelta(weeks=1),
                 'this_month': relativedelta(months=1), 'last_month': relativedelta(months=1),
                 'this_quarter': relativedelta(months=3), 'last_quarter': relativedelta(months=3),
                 'this_year': relativedelta(years=1), 'last_year': relativedelta(years=1)}.get(self.period)
        if shift:
            start = self._axs_local_date(self.date_from) - shift
            end = self._axs_local_date(self.date_to + timedelta(seconds=1)) - shift - timedelta(days=1)
            return self._axs_utc(start), self._axs_utc(end, end=True)
        length = self.date_to - self.date_from
        return self.date_from - length - timedelta(seconds=1), self.date_from - timedelta(seconds=1)

    @api.depends('report_type', 'date_from', 'date_to')
    def _compute_name(self):
        for wizard in self:
            title = wizard._axs_title() if wizard.report_type else _('Sales Report')
            if wizard.date_from and wizard.date_to:
                start, end = wizard._axs_local_date(wizard.date_from), wizard._axs_local_date(wizard.date_to)
                title = '%s, %s - %s' % (title, format_date(self.env, start), format_date(self.env, end))
            wizard.name = title

    @api.depends('company_ids')
    def _compute_currency_id(self):
        for wizard in self:
            wizard.currency_id = (wizard.company_ids[:1] or self.env.company).currency_id

    @api.depends_context('uid')
    def _compute_can_see_all(self):
        allowed = self._axs_can_see_all()
        for wizard in self:
            wizard.can_see_all = allowed

    def _axs_can_see_all(self):
        user = self.env.user
        if self.report_type in INVOICE_REPORTS and user.has_group('account.group_account_invoice'):
            return True
        return user.has_group('sales_team.group_sale_salesman_all_leads')

    @api.constrains('date_from', 'date_to', 'compare_from', 'compare_to', 'top_count')
    def _check_dates(self):
        for wizard in self:
            if wizard.date_from and wizard.date_to and wizard.date_from > wizard.date_to:
                raise ValidationError(_('The start of the period must be before its end.'))
            if wizard.compare_from and wizard.compare_to and wizard.compare_from > wizard.compare_to:
                raise ValidationError(_('The start of the comparison period must be before its end.'))
            if wizard.top_count < 0:
                raise ValidationError(_('The number of items cannot be negative.'))

    # ---------------------------------------------------------------- actions
    def _axs_title(self):
        return dict(self._fields['report_type']._description_selection(self.env))[self.report_type]

    def action_preview(self):
        self.ensure_one()
        data = self._axs_display_data()
        self.preview_html = self.env['ir.qweb']._render('axs_sale_reports.report_body', {'data': data})
        return {
            'type': 'ir.actions.act_window', 'name': data['title'], 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'views': [(self.env.ref('axs_sale_reports.view_sale_report_preview').id, 'form')],
            'target': 'current',
        }

    def action_options(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': self._axs_title(), 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'views': [(self.env.ref('axs_sale_reports.view_sale_report_wizard').id, 'form')],
            'target': 'new',
        }

    def action_pdf(self):
        self.ensure_one()
        return self.env.ref('axs_sale_reports.action_report_sale_reports').report_action(self)

    def action_xlsx(self):
        self.ensure_one()
        data = self._axs_data()
        name = '%s %s.xlsx' % (data['title'], fields.Date.to_string(self._axs_local_date(self.date_to)))
        attachment = self.env['ir.attachment'].create({
            'name': name, 'raw': self._axs_xlsx(data), 'res_model': self._name, 'res_id': self.id,
        })
        return {'type': 'ir.actions.act_url', 'url': '/web/content/%s?download=true' % attachment.id,
                'target': 'self'}

    # ---------------------------------------------------------------- formatting
    def _axs_period_text(self, start, end):
        return '%s - %s' % (format_datetime(self.env, start, dt_format='short'),
                            format_datetime(self.env, end, dt_format='short'))

    def _axs_fmt_spec(self):
        """Number, money and date formats of the user's language, computed once per report."""
        lang = self.env['res.lang']._lang_get(self.env.user.lang or 'en_US')
        currency = self.currency_id or self.env.company.currency_id
        return {
            'decimal': lang.decimal_point or '.', 'thousands': lang.thousands_sep or '',
            'date': lang.date_format or '%m/%d/%Y', 'time': '%H:%M', 'tz': self._axs_tz(),
            'symbol': currency.symbol or '', 'after': currency.position == 'after',
            'digits': currency.decimal_places,
        }

    def _axs_number(self, value, digits, spec):
        if abs(value) < 0.5 * 10 ** -digits:
            value = 0.0  # no "-0.00"
        text = '{:,.{}f}'.format(value, digits)
        return text.replace(',', '\x00').replace('.', spec['decimal']).replace('\x00', spec['thousands'])

    def _axs_fmt(self, value, kind):
        if value is None or value == '':
            return ''
        spec = self.env.context.get('axs_fmt') or self._axs_fmt_spec()
        if kind == 'money':
            amount = self._axs_number(value, spec['digits'], spec)
            return '%s\u00a0%s' % (amount, spec['symbol']) if spec['after'] else '%s\u00a0%s' % (spec['symbol'],
                                                                                                    amount)
        if kind == 'qty':
            return self._axs_number(value, 2, spec)
        if kind == 'int':
            return self._axs_number(int(value), 0, spec)
        if kind == 'percent':
            return '%s%%' % self._axs_number(value, 1, spec)
        if kind == 'date':
            return value.strftime(spec['date'])
        if kind == 'datetime':
            local = pytz.UTC.localize(value).astimezone(spec['tz'])
            return local.strftime('%s %s' % (spec['date'], spec['time']))
        return str(value)

    def _axs_section(self, title, columns, rows, total=True, note=None):
        """Columns: [(label, kind)]. Rows: [(cells, css class or None)]. Totals sum money, qty and int columns."""
        out_rows = []
        for cells, css in rows:
            out_rows.append({'css': css or '', 'cells': [
                {'v': value, 't': self._axs_fmt(value, kind), 'k': kind}
                for value, (_label, kind) in zip(cells, columns)]})
        total_row = None
        if total and rows:
            total_row = []
            for index, (_label, kind) in enumerate(columns):
                if index == 0:
                    total_row.append({'v': _('Total'), 't': _('Total'), 'k': 'text'})
                elif kind in ('money', 'qty', 'int'):
                    value = sum((cells[index] or 0.0) for cells, _css in rows
                                if isinstance(cells[index], (int, float)))
                    total_row.append({'v': value, 't': self._axs_fmt(value, kind), 'k': kind})
                else:
                    total_row.append({'v': '', 't': '', 'k': kind})
        return {'title': title, 'note': note, 'columns': [{'label': label, 'k': kind} for label, kind in columns],
                'rows': out_rows, 'total': total_row}

    def _axs_filters_text(self):
        parts = [_('Companies: %s') % ', '.join(self.company_ids.mapped('name'))]
        for label, records in ((_('Sales teams'), self.team_ids), (_('Salespersons'), self._axs_users()),
                               (_('Customers'), self.partner_ids), (_('Categories'), self.categ_ids),
                               (_('Products'), self.product_ids)):
            if records:
                names = records[:6].mapped('display_name')
                parts.append('%s: %s%s' % (label, ', '.join(names), '...' if len(records) > 6 else ''))
        return '; '.join(parts)

    def _axs_data(self):
        """The report as sections of rows, used by the preview, the PDF and the Excel file."""
        self.ensure_one()
        self = self.with_context(axs_fmt=self._axs_fmt_spec())  # noqa: PLW0642
        builder = getattr(self, '_axs_build_%s' % self.report_type)
        sections, summary = builder()
        return {
            'title': self._axs_title(),
            'period': self._axs_period_text(self.date_from, self.date_to),
            'filters': self._axs_filters_text(),
            'company': ', '.join(self.company_ids.mapped('name')),
            'currency': self.currency_id.name,
            'sections': sections,
            'summary': summary or [],
            'printed': format_datetime(self.env, fields.Datetime.now(), dt_format='short'),
            'user': self.env.user.name,
        }

    def _axs_display_data(self):
        """The report for the screen and the PDF: very long reports are cut, with a note."""
        data = self._axs_data()
        total = sum(len(section['rows']) for section in data['sections'])
        if total <= DISPLAY_LIMIT:
            return data
        budget = DISPLAY_LIMIT
        sections = []
        for section in data['sections']:
            if budget <= 0:
                break
            if len(section['rows']) > budget:
                section = dict(section, rows=section['rows'][:budget], total=None)
            budget -= len(section['rows'])
            sections.append(section)
        data['sections'] = sections
        data['truncated'] = _('Showing the first %(shown)s of %(total)s rows. Download the Excel file for all rows.',
                              shown='{:,}'.format(DISPLAY_LIMIT), total='{:,}'.format(total))
        return data

    def _axs_xlsx(self, data):
        try:
            import xlsxwriter
        except ImportError as error:
            raise UserError(_('The Python library xlsxwriter is required for Excel files.')) from error
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        title = book.add_format({'bold': True, 'font_size': 14, 'font_color': '#18244a'})
        muted = book.add_format({'font_color': '#6c757d'})
        section = book.add_format({'bold': True, 'font_size': 12, 'font_color': '#18244a'})
        head = book.add_format({'bold': True, 'bg_color': '#18244a', 'font_color': '#ffffff', 'border': 1,
                                'text_wrap': True, 'valign': 'vcenter'})
        formats = {
            'money': book.add_format({'num_format': '#,##0.00'}),
            'qty': book.add_format({'num_format': '#,##0.00'}),
            'int': book.add_format({'num_format': '#,##0'}),
            'percent': book.add_format({'num_format': '0.0"%"'}),
            'date': book.add_format({'num_format': 'yyyy-mm-dd'}),
            'datetime': book.add_format({'num_format': 'yyyy-mm-dd hh:mm'}),
        }
        red = {key: book.add_format({'num_format': fmt.num_format, 'font_color': '#c0392b'})
               for key, fmt in formats.items()}
        red_text = book.add_format({'font_color': '#c0392b'})
        total_fmt = book.add_format({'bold': True, 'num_format': '#,##0.00', 'top': 2})
        total_txt = book.add_format({'bold': True, 'top': 2})
        total_pct = book.add_format({'bold': True, 'num_format': '0.0"%"', 'top': 2})
        sheet = book.add_worksheet(data['title'][:31])
        sheet.write(0, 0, data['title'], title)
        sheet.write(1, 0, data['period'], muted)
        sheet.write(2, 0, data['filters'], muted)
        sheet.write(3, 0, _('Amounts in %s') % data['currency'], muted)
        row = 5
        widths = {}
        for label, value in data['summary']:
            sheet.write(row, 0, label, muted)
            sheet.write(row, 1, value)
            row += 1
        if data['summary']:
            row += 1
        tz = self._axs_tz()
        for block in data['sections']:
            if block['title']:
                sheet.write(row, 0, block['title'], section)
                row += 1
            for col, column in enumerate(block['columns']):
                sheet.write(row, col, column['label'], head)
                widths[col] = max(widths.get(col, 10), min(len(column['label']) + 2, 40))
            first = row + 1
            for line in block['rows']:
                row += 1
                for col, cell in enumerate(line['cells']):
                    kind, value = cell['k'], cell['v']
                    is_red = 'refund' in line['css'] or 'lost' in line['css']
                    if value in (None, ''):
                        continue
                    if kind in ('money', 'qty', 'int', 'percent') and isinstance(value, (int, float)):
                        sheet.write_number(row, col, value, (red if is_red else formats)[kind])
                    elif kind == 'date' and isinstance(value, date):
                        sheet.write_datetime(row, col, datetime.combine(value, time.min), formats['date'])
                    elif kind == 'datetime' and isinstance(value, datetime):
                        local = pytz.UTC.localize(value).astimezone(tz).replace(tzinfo=None)
                        sheet.write_datetime(row, col, local, formats['datetime'])
                    else:
                        sheet.write(row, col, str(value), red_text if is_red else None)
                        widths[col] = max(widths.get(col, 10), min(len(str(value)) + 2, 45))
            if block['total']:
                row += 1
                for col, cell in enumerate(block['total']):
                    if col == 0:
                        sheet.write(row, col, cell['t'], total_txt)
                    elif cell['k'] in ('money', 'qty', 'int') and block['rows']:
                        letter = xlsxwriter.utility.xl_col_to_name(col)
                        sheet.write_formula(row, col, '=SUM(%s%s:%s%s)' % (letter, first + 1, letter, row),
                                            total_fmt, cell['v'])
                    elif cell['k'] == 'percent' and isinstance(cell['v'], (int, float)):
                        sheet.write_number(row, col, cell['v'], total_pct)
                    else:
                        sheet.write_blank(row, col, None, total_txt)
            if not block['rows']:
                row += 1
                sheet.write(row, 0, _('No data'), muted)
            row += 2
        for col, width in widths.items():
            sheet.set_column(col, col, width)
        sheet.set_landscape()
        sheet.fit_to_pages(1, 0)
        book.close()
        return output.getvalue()
