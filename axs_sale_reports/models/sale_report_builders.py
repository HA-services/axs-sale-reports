from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

import odoo
from odoo import _, models
from odoo.exceptions import UserError

WEEKDAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']


class AxsSaleReportBuilders(models.TransientModel):
    """Data of the eleven reports. Records are read with the rights of the user, in a few batched reads."""
    _inherit = 'axs.sale.report.wizard'

    # ---------------------------------------------------------------- scope
    def _axs_read(self, model, domain, fields_list, order=None, sudo=False):
        """Read raw values (ids for relations) of the records matching the domain.

        The ORM builds the query (domain, record rules, multi-company) and stored columns are fetched in one SELECT:
        reading 100,000 order lines through ``read()`` costs seconds of formatting alone. Many2many values come from
        one query on their relation table. Other fields fall back to ``read()``."""
        Model = self.env[model].sudo() if sudo else self.env[model]
        if odoo.release.version_info[0] < 18:
            Model.check_access_rights('read')
        else:
            Model.browse().check_access('read')
        fields_map = {name: Model._fields[name] for name in fields_list}
        if any(not f.store or f.type in ('one2many', 'binary') or (f.type == 'many2many' and not f.relation)
               or getattr(f, 'translate', False) for f in fields_map.values()):
            return Model.search(domain, order=order).read(fields_list, load=None)
        columns = [name for name, f in fields_map.items() if f.type != 'many2many']
        self.env.flush_all()  # the domain and the columns are read in SQL
        query = Model._search(domain, order=order)
        if not hasattr(query, 'select'):  # Odoo 16 answers a domain that can match nothing with a plain list
            return Model.browse(query).read(fields_list, load=None)
        table = Model._table
        selected = ['"%s"."id"' % table] + ['"%s"."%s"' % (table, name) for name in columns]
        if odoo.release.version_info[0] < 17:  # Query.select returns (string, params)
            sql, params = query.select(*selected)
            self.env.cr.execute(sql, params)
        else:
            from odoo.tools import SQL
            self.env.cr.execute(query.select(*[SQL(column) for column in selected]))
        rows = self.env.cr.dictfetchall()
        for row in rows:
            for name in columns:
                if isinstance(row[name], Decimal):
                    row[name] = float(row[name])
                elif row[name] is None and fields_map[name].type in ('float', 'monetary', 'integer'):
                    row[name] = 0.0
        for name, f in fields_map.items():
            if f.type != 'many2many':
                continue
            values = defaultdict(list)
            if rows:
                self.env.cr.execute('SELECT "%s", "%s" FROM "%s" WHERE "%s" IN %%s' % (
                    f.column1, f.column2, f.relation, f.column1), [tuple(row['id'] for row in rows)])
                for left, right in self.env.cr.fetchall():
                    values[left].append(right)
            for row in rows:
                row[name] = values.get(row['id'], [])
        return rows

    def _axs_users(self):
        """Salespersons in scope: the user alone when they may only see their own documents."""
        if not self._axs_can_see_all():
            return self.env.user
        return self.user_ids

    def _axs_order_domain(self, start, end):
        Order = self.env['sale.order']
        domain = [('date_order', '>=', start), ('date_order', '<=', end), ('company_id', 'in', self.company_ids.ids)]
        has_locked = 'locked' in Order._fields
        state = self.order_state
        if state == 'confirmed':
            domain.append(('state', 'in', ('sale', 'done')))
        elif state == 'all':
            domain.append(('state', '!=', 'cancel'))
        elif state in ('draft', 'sent'):
            domain.append(('state', '=', state))
        elif state == 'sale':
            domain.append(('state', '=', 'sale'))
            if has_locked:
                domain.append(('locked', '=', False))
        elif state == 'locked':
            domain += [('state', '=', 'sale'), ('locked', '=', True)] if has_locked else [('state', '=', 'done')]
        if self.team_ids:
            domain.append(('team_id', 'in', self.team_ids.ids))
        users = self._axs_users()
        if users:
            domain.append(('user_id', 'in', users.ids))
        if self.partner_ids:
            domain.append(('partner_id', 'child_of', self.partner_ids.ids))
        return domain

    def _axs_orders(self, start=None, end=None):
        """Orders of the period: id -> values, amounts in company currency."""
        fields_list = ['name', 'date_order', 'partner_id', 'user_id', 'team_id', 'state', 'company_id',
                       'currency_rate', 'amount_untaxed', 'amount_tax', 'amount_total']
        rows = self._axs_read('sale.order', self._axs_order_domain(start or self.date_from, end or self.date_to),
                              fields_list, order='date_order, id')
        for row in rows:
            rate = row['currency_rate'] or 1.0
            row['rate'] = rate
            for key in ('amount_untaxed', 'amount_tax', 'amount_total'):
                row[key] = row[key] / rate
        return {row['id']: row for row in rows}

    def _axs_lines(self, orders):
        """Product lines of the orders (one read), quantities in the product unit, amounts in company currency."""
        if not orders:
            return []
        Line = self.env['sale.order.line']
        uom_field = 'product_uom_id' if 'product_uom_id' in Line._fields else 'product_uom'
        tax_field = 'tax_ids' if 'tax_ids' in Line._fields else 'tax_id'
        fields_list = ['order_id', 'product_id', uom_field, 'product_uom_qty', 'qty_delivered', 'price_subtotal',
                       'price_tax', 'price_total', tax_field]
        has_cost = 'purchase_price' in Line._fields
        if has_cost:
            fields_list.append('purchase_price')
        domain = [('order_id', 'in', list(orders)), ('display_type', '=', False), ('product_id', '!=', False)]
        if self.product_ids:
            domain.append(('product_id', 'in', self.product_ids.ids))
        if self.categ_ids:
            domain.append(('product_id.categ_id', 'child_of', self.categ_ids.ids))
        rows = self._axs_read('sale.order.line', domain, fields_list)
        products = self._axs_products({row['product_id'] for row in rows})
        factors = {}
        Uom = self.env['uom.uom']
        for row in rows:
            order = orders[row['order_id']]
            product = products[row['product_id']]
            line_uom = row[uom_field]
            if line_uom and line_uom != product['uom_id']:
                key = (line_uom, product['uom_id'])
                if key not in factors:
                    factors[key] = Uom.browse(line_uom)._compute_quantity(1.0, Uom.browse(product['uom_id']),
                                                                          round=False)
                factor = factors[key]
            else:
                factor = 1.0
            row['qty'] = row['product_uom_qty'] * factor
            row['qty_delivered_p'] = row['qty_delivered'] * factor
            rate = order['rate']
            row['untaxed'] = row['price_subtotal'] / rate
            row['tax'] = row['price_tax'] / rate
            row['total'] = row['price_total'] / rate
            row['taxes'] = tuple(sorted(row[tax_field] or []))
            if has_cost and row.get('purchase_price'):
                row['cost'] = row['purchase_price'] / rate * row['product_uom_qty']
            else:
                row['cost'] = product['standard_price'] * row['qty']
            row['order'] = order
        return rows

    def _axs_products(self, product_ids):
        Product = self.env['product.product'].with_context(active_test=False).with_company(self.company_ids[:1])
        products = Product.browse(list(product_ids))
        result = {}
        for product in products:
            result[product.id] = {'name': product.display_name, 'categ_id': product.categ_id.id,
                                  'categ': product.categ_id.display_name, 'uom_id': product.uom_id.id,
                                  'uom': product.uom_id.name, 'standard_price': product.standard_price}
        return result

    def _axs_names(self, model, ids):
        ids = [i for i in ids if i]
        records = self.env[model].with_context(active_test=False).browse(ids)
        return {record.id: record.display_name for record in records}

    def _axs_invoices(self, customer_only=True):
        start = self._axs_local_date(self.date_from)
        end = self._axs_local_date(self.date_to)
        types = ['out_invoice', 'out_refund']
        if not customer_only and self.include_bills:
            types += ['in_invoice', 'in_refund']
        domain = [('move_type', 'in', types), ('state', '=', 'posted'), ('invoice_date', '>=', start),
                  ('invoice_date', '<=', end), ('company_id', 'in', self.company_ids.ids)]
        users = self._axs_users()
        if users:
            domain += ['|', ('move_type', 'in', ('in_invoice', 'in_refund')), ('invoice_user_id', 'in', users.ids)]
        if self.team_ids:
            domain += ['|', ('move_type', 'in', ('in_invoice', 'in_refund')), ('team_id', 'in', self.team_ids.ids)]
        if self.partner_ids:
            domain.append(('partner_id', 'child_of', self.partner_ids.ids))
        fields_list = ['name', 'invoice_date', 'invoice_date_due', 'partner_id', 'invoice_user_id', 'move_type',
                       'amount_total_signed', 'amount_residual_signed', 'payment_state', 'company_id']
        return self._axs_read('account.move', domain, fields_list, order='invoice_date, name')

    # ---------------------------------------------------------------- 1. day-wise product sales
    def _axs_build_day_wise(self):
        orders = self._axs_orders()
        lines = self._axs_lines(orders)
        if self.day_columns == 'date':
            start, end = self._axs_local_date(self.date_from), self._axs_local_date(self.date_to)
            if (end - start).days > 30:
                raise UserError(_('Daily columns are limited to 31 days. Shorten the period or use the days of the '
                                  'week.'))
            keys = [start + timedelta(days=i) for i in range((end - start).days + 1)]
            labels = [self._axs_fmt(day, 'date') for day in keys]
            key_of = self._axs_local_date
        else:
            keys = list(range(7))
            labels = [_(day) for day in WEEKDAYS]
            key_of = lambda moment: self._axs_local_date(moment).weekday()  # noqa: E731
        products = self._axs_products({line['product_id'] for line in lines})
        qty = defaultdict(lambda: defaultdict(float))
        amount = defaultdict(float)
        for line in lines:
            qty[line['product_id']][key_of(line['order']['date_order'])] += line['qty']
            amount[line['product_id']] += line['untaxed']
        rows = []
        for product_id in sorted(qty, key=lambda p: products[p]['name']):
            cells = [products[product_id]['name']] + [qty[product_id].get(key, 0.0) for key in keys]
            cells += [sum(qty[product_id].values()), amount[product_id]]
            rows.append((cells, None))
        columns = [(_('Product'), 'text')] + [(label, 'qty') for label in labels] + [
            (_('Total Qty'), 'qty'), (_('Untaxed Amount'), 'money')]
        return [self._axs_section(None, columns, rows)], [(_('Orders'), len(orders))]

    # ---------------------------------------------------------------- 2. sales details
    def _axs_build_details(self):
        orders = self._axs_orders()
        lines = self._axs_lines(orders)
        products = self._axs_products({line['product_id'] for line in lines})
        by_product = defaultdict(lambda: [0.0, 0.0, 0.0])
        by_taxes = defaultdict(lambda: [0.0, 0.0])
        for line in lines:
            item = by_product[line['product_id']]
            item[0] += line['qty']
            item[1] += line['untaxed']
            item[2] += line['total']
            tax_item = by_taxes[line['taxes']]
            tax_item[0] += line['untaxed']
            tax_item[1] += line['tax']
        product_rows = [([products[p]['name'], products[p]['uom'], v[0], v[1], v[2]], None)
                        for p, v in sorted(by_product.items(), key=lambda kv: -kv[1][1])]
        tax_names = self._axs_names('account.tax', {t for key in by_taxes for t in key})
        tax_rows = [([', '.join(tax_names.get(t, '') for t in key) or _('No tax'), v[0], v[1]], None)
                    for key, v in sorted(by_taxes.items(), key=lambda kv: -kv[1][1])]
        payment_rows = self._axs_payment_rows(self._axs_order_invoices(list(orders)))
        sections = [
            self._axs_section(_('Products'), [(_('Product'), 'text'), (_('Unit'), 'text'), (_('Quantity'), 'qty'),
                                              (_('Untaxed'), 'money'), (_('Total'), 'money')], product_rows),
            self._axs_section(_('Taxes'), [(_('Taxes'), 'text'), (_('Base'), 'money'), (_('Tax Amount'), 'money')],
                              tax_rows),
            self._axs_section(_('Payments received on these orders'),
                              [(_('Payment Method'), 'text'), (_('Amount'), 'money')], payment_rows,
                              note=_('Payments reconciled with the posted invoices of these orders.')),
        ]
        summary = [(_('Orders'), len(orders)),
                   (_('Untaxed'), self._axs_fmt(sum(o['amount_untaxed'] for o in orders.values()), 'money')),
                   (_('Taxes'), self._axs_fmt(sum(o['amount_tax'] for o in orders.values()), 'money')),
                   (_('Total'), self._axs_fmt(sum(o['amount_total'] for o in orders.values()), 'money'))]
        return sections, summary

    def _axs_order_invoices(self, order_ids):
        """Posted customer invoices and refunds of the orders: invoice id -> set of order ids."""
        if not order_ids:
            return {}
        rows = self._axs_read('sale.order.line', [('order_id', 'in', order_ids), ('invoice_lines', '!=', False)],
                              ['order_id', 'invoice_lines'])
        aml_to_orders = defaultdict(set)
        for row in rows:
            for aml in row['invoice_lines']:
                aml_to_orders[aml].add(row['order_id'])
        if not aml_to_orders:
            return {}
        amls = self._axs_read('account.move.line', [('id', 'in', list(aml_to_orders)), ('move_id.state', '=', 'posted'),
                                                    ('move_id.move_type', 'in', ('out_invoice', 'out_refund'))],
                              ['move_id'])
        invoices = defaultdict(set)
        for aml in amls:
            invoices[aml['move_id']] |= aml_to_orders[aml['id']]
        return invoices

    def _axs_payment_amounts(self, invoice_ids):
        """Amount paid per invoice and per payment journal, from the reconciliations (company currency)."""
        if not invoice_ids:
            return {}, {}
        # sudo: reconciliations of invoices the user could read
        lines = self._axs_read('account.move.line', [('move_id', 'in', list(invoice_ids)), (
            'account_id.account_type', 'in', ('asset_receivable', 'liability_payable'))], ['move_id'], sudo=True)
        line_move = {line['id']: line['move_id'] for line in lines}
        if not line_move:
            return {}, {}
        partials = self._axs_read('account.partial.reconcile', ['|', ('debit_move_id', 'in', list(line_move)),
                                                                 ('credit_move_id', 'in', list(line_move))],
                                  ['debit_move_id', 'credit_move_id', 'amount'], sudo=True)
        counterpart = {}
        for partial in partials:
            own = partial['debit_move_id'] if partial['debit_move_id'] in line_move else partial['credit_move_id']
            other = partial['credit_move_id'] if own == partial['debit_move_id'] else partial['debit_move_id']
            counterpart[partial['id']] = (line_move[own], other, partial['amount'])
        other_lines = self._axs_read('account.move.line', [('id', 'in', [c[1] for c in counterpart.values()])],
                                     ['journal_id', 'move_id'], sudo=True)
        other_journal = {line['id']: line['journal_id'] for line in other_lines}
        other_move = {line['id']: line['move_id'] for line in other_lines}
        per_invoice = defaultdict(float)
        per_journal = defaultdict(float)
        for invoice, other, amount in counterpart.values():
            if other_move.get(other) in invoice_ids:
                continue  # credit note reconciled with its invoice: not a payment
            per_invoice[invoice] += amount
            per_journal[other_journal.get(other)] += amount
        return per_invoice, per_journal

    def _axs_payment_rows(self, invoice_ids):
        _per_invoice, per_journal = self._axs_payment_amounts(set(invoice_ids))
        journals = self._axs_names('account.journal', set(per_journal))
        return [([journals.get(j, _('Other')), amount], None)
                for j, amount in sorted(per_journal.items(), key=lambda kv: -kv[1])]

    # ---------------------------------------------------------------- 3. sales by salesperson
    def _axs_build_salesperson(self):
        orders = self._axs_orders()
        invoices = self._axs_order_invoices(list(orders))
        due = {}
        if invoices:
            for move in self._axs_read('account.move', [('id', 'in', list(invoices))],
                                       ['amount_residual_signed', 'amount_total_signed']):
                due[move['id']] = (move['amount_total_signed'], move['amount_residual_signed'])
        data = defaultdict(lambda: defaultdict(lambda: {'orders': 0, 'amount': 0.0, 'invoices': set()}))
        for order in orders.values():
            item = data[order['user_id']][order['partner_id']]
            item['orders'] += 1
            item['amount'] += order['amount_total']
        for invoice, order_ids in invoices.items():
            for order_id in order_ids:
                order = orders[order_id]
                data[order['user_id']][order['partner_id']]['invoices'].add(invoice)
        users = self._axs_names('res.users', set(data))
        partners = self._axs_names('res.partner', {p for items in data.values() for p in items})
        sections, summary = [], []
        for user_id in sorted(data, key=lambda u: users.get(u, '')):
            rows = []
            for partner_id, item in sorted(data[user_id].items(), key=lambda kv: -kv[1]['amount']):
                invoiced = sum(due[i][0] for i in item['invoices'] if i in due)
                residual = sum(due[i][1] for i in item['invoices'] if i in due)
                rows.append(([partners.get(partner_id, ''), item['orders'], item['amount'], invoiced,
                              invoiced - residual, residual], None))
            name = users.get(user_id) or _('No salesperson')
            sections.append(self._axs_section(
                name, [(_('Customer'), 'text'), (_('Orders'), 'int'), (_('Sales Amount'), 'money'),
                       (_('Invoiced'), 'money'), (_('Paid'), 'money'), (_('Amount Due'), 'money')], rows))
            summary.append((name, self._axs_fmt(sum(r[0][2] for r in rows), 'money')))
        return sections, summary

    # ---------------------------------------------------------------- 4. invoice payments
    def _axs_build_invoice_payment(self):
        moves = self._axs_invoices(customer_only=False)
        state = self.payment_state
        if state == 'paid':
            moves = [m for m in moves if m['payment_state'] in ('paid', 'in_payment')]
        elif state != 'all':
            moves = [m for m in moves if m['payment_state'] == state]
        per_invoice, per_journal = self._axs_payment_amounts({m['id'] for m in moves})
        partners = self._axs_names('res.partner', {m['partner_id'] for m in moves})
        users = self._axs_names('res.users', {m['invoice_user_id'] for m in moves})
        labels = dict(self.env['account.move']._fields['move_type']._description_selection(self.env))
        states = dict(self.env['account.move']._fields['payment_state']._description_selection(self.env))
        customer_rows, vendor_rows = [], []
        for move in moves:
            sign = -1 if move['move_type'] in ('out_refund', 'in_invoice') else 1
            total = move['amount_total_signed']
            residual = move['amount_residual_signed']
            paid = per_invoice.get(move['id'], 0.0) * sign
            cells = [move['name'], move['invoice_date'], partners.get(move['partner_id'], ''),
                     users.get(move['invoice_user_id'], ''), labels.get(move['move_type']), total, paid, residual,
                     states.get(move['payment_state'], move['payment_state'])]
            css = 'refund' if move['move_type'] in ('out_refund', 'in_refund') else None
            (vendor_rows if move['move_type'].startswith('in_') else customer_rows).append((cells, css))
        columns = [(_('Number'), 'text'), (_('Date'), 'date'), (_('Partner'), 'text'), (_('Salesperson'), 'text'),
                   (_('Type'), 'text'), (_('Total'), 'money'), (_('Paid'), 'money'), (_('Due'), 'money'),
                   (_('Payment Status'), 'text')]
        sections = [self._axs_section(_('Customer invoices and credit notes'), columns, customer_rows)]
        if self.include_bills:
            vendor_columns = [c for c in columns if c[0] != _('Salesperson')]
            vendor_rows = [([c for i, c in enumerate(cells) if i != 3], css) for cells, css in vendor_rows]
            sections.append(self._axs_section(_('Vendor bills and refunds'), vendor_columns, vendor_rows))
        journals = self._axs_names('account.journal', set(per_journal))
        sections.append(self._axs_section(
            _('Totals by payment method'), [(_('Payment Method'), 'text'), (_('Amount'), 'money')],
            [([journals.get(j, _('Other')), amount], None) for j, amount in
             sorted(per_journal.items(), key=lambda kv: -kv[1])]))
        summary = [(_('Documents'), len(moves)),
                   (_('Total due'), self._axs_fmt(sum(m['amount_residual_signed'] for m in moves
                                                      if m['move_type'].startswith('out_')), 'money'))]
        return sections, summary

    # ---------------------------------------------------------------- 5 and 6. top customers and products
    def _axs_rank(self, values, key, minimum):
        items = [(k, v) for k, v in values.items() if v[key] > minimum]
        items.sort(key=lambda kv: -kv[1][key])
        return items[:self.top_count] if self.top_count else items

    def _axs_customer_totals(self, start, end):
        totals = defaultdict(lambda: {'amount': 0.0, 'orders': 0})
        for order in self._axs_orders(start, end).values():
            totals[order['partner_id']]['amount'] += order['amount_untaxed']
            totals[order['partner_id']]['orders'] += 1
        return totals

    def _axs_product_totals(self, start, end):
        totals = defaultdict(lambda: {'qty': 0.0, 'amount': 0.0})
        for line in self._axs_lines(self._axs_orders(start, end)):
            totals[line['product_id']]['qty'] += line['qty']
            totals[line['product_id']]['amount'] += line['untaxed']
        return totals

    def _axs_build_top_customers(self):
        return self._axs_build_top('customer')

    def _axs_build_top_products(self):
        return self._axs_build_top('product')

    def _axs_build_top(self, kind):
        is_customer = kind == 'customer'
        getter = self._axs_customer_totals if is_customer else self._axs_product_totals
        key = 'amount' if is_customer else 'qty'
        minimum = self.min_amount if is_customer else self.min_qty
        current = getter(self.date_from, self.date_to)
        if not is_customer and self.min_amount:
            current = {k: v for k, v in current.items() if v['amount'] > self.min_amount}
        names = (self._axs_names('res.partner', set(current)) if is_customer
                 else {k: v['name'] for k, v in self._axs_products(set(current)).items()})
        label = _('Customer') if is_customer else _('Product')
        top = self._axs_rank(current, key, minimum)
        grand = sum(v['amount'] for v in current.values()) or 0.0
        if self.mode == 'basic':
            if is_customer:
                columns = [(_('Rank'), 'int'), (label, 'text'), (_('Orders'), 'int'), (_('Untaxed Sales'), 'money'),
                           (_('Share'), 'percent')]
                rows = [([i, names.get(k, ''), v['orders'], v['amount'], v['amount'] / grand * 100 if grand else 0],
                         None) for i, (k, v) in enumerate(top, start=1)]
            else:
                columns = [(_('Rank'), 'int'), (label, 'text'), (_('Quantity'), 'qty'), (_('Untaxed Sales'), 'money'),
                           (_('Share'), 'percent')]
                rows = [([i, names.get(k, ''), v['qty'], v['amount'], v['amount'] / grand * 100 if grand else 0],
                         None) for i, (k, v) in enumerate(top, start=1)]
            section = self._axs_section(None, columns, rows, total=False)
            section['bars'] = [{'label': r[0][1], 'value': r[0][3], 'share': r[0][4]} for r in rows]
            return [section], [(_('All %s') % (_('customers') if is_customer else _('products')), len(current)),
                               (_('Total untaxed sales'), self._axs_fmt(grand, 'money'))]
        start_b, end_b = self._axs_compare_bounds()
        previous = getter(start_b, end_b)
        if not is_customer and self.min_amount:
            previous = {k: v for k, v in previous.items() if v['amount'] > self.min_amount}
        top_b = self._axs_rank(previous, key, minimum)
        rank_a = {k: i for i, (k, _v) in enumerate(top, start=1)}
        rank_b = {k: i for i, (k, _v) in enumerate(top_b, start=1)}
        if is_customer:
            names.update(self._axs_names('res.partner', set(rank_b)))
        else:
            names.update({k: v['name'] for k, v in self._axs_products(set(rank_b)).items()})
        kind_cell = 'money' if is_customer else 'qty'
        rows = []
        for k in list(rank_a) + [k for k in rank_b if k not in rank_a]:
            value_a = current.get(k, {}).get(key, 0.0)
            value_b = previous.get(k, {}).get(key, 0.0)
            if k not in current:
                status, css = _('Lost'), 'lost'
            elif k not in previous:
                status, css = _('New'), 'new'
            else:
                status, css = '', None
            rows.append(([rank_a.get(k), names.get(k, ''), value_a, rank_b.get(k), value_b, value_a - value_b,
                          status], css))
        measure = _('Sales') if is_customer else _('Quantity')
        columns = [(_('Rank'), 'int'), (label, 'text'), ('%s %s' % (measure, _('(period)')), kind_cell),
                   (_('Previous Rank'), 'int'), ('%s %s' % (measure, _('(comparison)')), kind_cell),
                   (_('Difference'), kind_cell), (_('Status'), 'text')]
        note = _('Comparison period: %s') % self._axs_period_text(start_b, end_b)
        return [self._axs_section(None, columns, rows, total=False, note=note)], [
            (_('New'), sum(1 for r in rows if r[1] == 'new')), (_('Lost'), sum(1 for r in rows if r[1] == 'lost'))]

    # ---------------------------------------------------------------- 7. customer sales analysis
    def _axs_build_customer_analysis(self):
        orders = self._axs_orders()
        partners = self._axs_names('res.partner', {o['partner_id'] for o in orders.values()})
        sections = []
        if self.analysis_base == 'orders':
            users = self._axs_names('res.users', {o['user_id'] for o in orders.values()})
            states = dict(self.env['sale.order']._fields['state']._description_selection(self.env))
            grouped = defaultdict(list)
            for order in orders.values():
                grouped[order['partner_id']].append(order)
            for partner_id in sorted(grouped, key=lambda p: partners.get(p, '')):
                rows = [([o['name'], o['date_order'], users.get(o['user_id'], ''), states.get(o['state'], o['state']),
                          o['amount_untaxed'], o['amount_tax'], o['amount_total']], None) for o in grouped[partner_id]]
                sections.append(self._axs_section(partners.get(partner_id, ''), [
                    (_('Order'), 'text'), (_('Date'), 'datetime'), (_('Salesperson'), 'text'), (_('Status'), 'text'),
                    (_('Untaxed'), 'money'), (_('Taxes'), 'money'), (_('Total'), 'money')], rows))
        else:
            lines = self._axs_lines(orders)
            products = self._axs_products({line['product_id'] for line in lines})
            grouped = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0]))
            for line in lines:
                item = grouped[line['order']['partner_id']][line['product_id']]
                item[0] += line['qty']
                item[1] += line['untaxed']
                item[2] += line['total']
            for partner_id in sorted(grouped, key=lambda p: partners.get(p, '')):
                rows = [([products[p]['name'], products[p]['uom'], v[0], v[1] / v[0] if v[0] else 0.0, v[1], v[2]],
                         None) for p, v in sorted(grouped[partner_id].items(), key=lambda kv: -kv[1][1])]
                sections.append(self._axs_section(partners.get(partner_id, ''), [
                    (_('Product'), 'text'), (_('Unit'), 'text'), (_('Quantity'), 'qty'), (_('Average Price'), 'money'),
                    (_('Untaxed'), 'money'), (_('Total'), 'money')], rows))
        return sections, [(_('Customers'), len(sections)), (_('Orders'), len(orders))]

    # ---------------------------------------------------------------- 8. product profit
    def _axs_build_profit(self):
        orders = self._axs_orders()
        lines = self._axs_lines(orders)
        products = self._axs_products({line['product_id'] for line in lines})
        partners = self._axs_names('res.partner', {o['partner_id'] for o in orders.values()})
        columns_tail = [(_('Quantity'), 'qty'), (_('Revenue'), 'money'), (_('Cost'), 'money'), (_('Profit'), 'money'),
                        (_('Margin'), 'percent')]

        def figures(item):
            profit = item[1] - item[2]
            return [item[0], item[1], item[2], profit, profit / item[1] * 100 if item[1] else 0.0]

        grouped = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0]))
        for line in lines:
            first = line['order']['partner_id'] if self.profit_group in ('customer', 'both') else 0
            second = line['product_id'] if self.profit_group in ('product', 'both') else 0
            item = grouped[first][second]
            item[0] += line['qty']
            item[1] += line['untaxed']
            item[2] += line['cost']
        sections = []
        if self.profit_group == 'both':
            for partner_id in sorted(grouped, key=lambda p: partners.get(p, '')):
                rows = [([products[p]['name']] + figures(v), 'loss' if v[1] < v[2] else None)
                        for p, v in sorted(grouped[partner_id].items(), key=lambda kv: -(kv[1][1] - kv[1][2]))]
                sections.append(self._axs_section(partners.get(partner_id, ''), [(_('Product'), 'text')] + columns_tail,
                                                  rows))
        else:
            flat = {}
            for first, items in grouped.items():
                for second, item in items.items():
                    flat[first or second] = item
            names = partners if self.profit_group == 'customer' else {k: v['name'] for k, v in products.items()}
            label = _('Customer') if self.profit_group == 'customer' else _('Product')
            rows = [([names.get(k, '')] + figures(v), 'loss' if v[1] < v[2] else None)
                    for k, v in sorted(flat.items(), key=lambda kv: -(kv[1][1] - kv[1][2]))]
            sections.append(self._axs_section(None, [(label, 'text')] + columns_tail, rows))
        revenue = sum(line['untaxed'] for line in lines)
        cost = sum(line['cost'] for line in lines)
        for block in sections:
            if block['total']:
                margin = (block['total'][4]['v'] / block['total'][2]['v'] * 100) if block['total'][2]['v'] else 0.0
                block['total'][-1] = {'v': margin, 't': self._axs_fmt(margin, 'percent'), 'k': 'percent'}
        return sections, [(_('Revenue'), self._axs_fmt(revenue, 'money')), (_('Cost'), self._axs_fmt(cost, 'money')),
                          (_('Profit'), self._axs_fmt(revenue - cost, 'money')),
                          (_('Margin'), self._axs_fmt((revenue - cost) / revenue * 100 if revenue else 0.0,
                                                      'percent'))]

    # ---------------------------------------------------------------- 9. invoice summary
    def _axs_build_invoice_summary(self):
        moves = self._axs_invoices()
        if self.invoice_state == 'open':
            moves = [m for m in moves if m['payment_state'] in ('not_paid', 'partial')]
        elif self.invoice_state == 'paid':
            moves = [m for m in moves if m['payment_state'] in ('paid', 'in_payment')]
        else:
            moves = [m for m in moves if m['payment_state'] in ('not_paid', 'partial', 'paid', 'in_payment')]
        partners = self._axs_names('res.partner', {m['partner_id'] for m in moves})
        users = self._axs_names('res.users', {m['invoice_user_id'] for m in moves})
        companies = self._axs_names('res.company', {m['company_id'] for m in moves})
        states = dict(self.env['account.move']._fields['payment_state']._description_selection(self.env))
        today = self._axs_local_date(self.date_to)

        def row(m):
            overdue = m['invoice_date_due'] and m['amount_residual_signed'] and m['invoice_date_due'] < today
            return ([m['name'], m['invoice_date'], m['invoice_date_due'], partners.get(m['partner_id'], ''),
                     users.get(m['invoice_user_id'], ''), companies.get(m['company_id'], ''), m['amount_total_signed'],
                     m['amount_total_signed'] - m['amount_residual_signed'], m['amount_residual_signed'],
                     states.get(m['payment_state'], '')],
                    'refund' if m['move_type'] == 'out_refund' else ('overdue' if overdue else None))
        columns = [(_('Number'), 'text'), (_('Date'), 'date'), (_('Due Date'), 'date'), (_('Customer'), 'text'),
                   (_('Salesperson'), 'text'), (_('Company'), 'text'), (_('Total'), 'money'), (_('Paid'), 'money'),
                   (_('Due'), 'money'), (_('Status'), 'text')]
        if self.group_by_customer:
            grouped = defaultdict(list)
            for move in moves:
                grouped[move['partner_id']].append(move)
            sections = [self._axs_section(partners.get(p, ''), [c for c in columns if c[0] != _('Customer')],
                                          [([c for i, c in enumerate(r[0]) if i != 3], r[1])
                                           for r in (row(m) for m in grouped[p])])
                        for p in sorted(grouped, key=lambda p: partners.get(p, ''))]
        else:
            sections = [self._axs_section(None, columns, [row(m) for m in moves])]
        return sections, [(_('Invoices'), len(moves)),
                          (_('Total'), self._axs_fmt(sum(m['amount_total_signed'] for m in moves), 'money')),
                          (_('Due'), self._axs_fmt(sum(m['amount_residual_signed'] for m in moves), 'money'))]

    # ---------------------------------------------------------------- 10. product sales indent
    def _axs_build_indent(self):
        orders = self._axs_orders()
        lines = self._axs_lines(orders)
        products = self._axs_products({line['product_id'] for line in lines})
        partners = self._axs_names('res.partner', {o['partner_id'] for o in orders.values()})
        grouped = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0]))
        for line in lines:
            item = grouped[line['order']['partner_id']][line['product_id']]
            item[0] += line['qty']
            item[1] += line['qty_delivered_p']
            item[2] += line['untaxed']
        sections = []
        for partner_id in sorted(grouped, key=lambda p: partners.get(p, '')):
            rows = [([products[p]['name'], products[p]['categ'], products[p]['uom'], v[0], v[1], max(v[0] - v[1], 0.0),
                      v[2]], None)
                    for p, v in sorted(grouped[partner_id].items(), key=lambda kv: products[kv[0]]['name'])]
            sections.append(self._axs_section(partners.get(partner_id, ''), [
                (_('Product'), 'text'), (_('Category'), 'text'), (_('Unit'), 'text'), (_('Ordered'), 'qty'),
                (_('Delivered'), 'qty'), (_('To Deliver'), 'qty'), (_('Untaxed'), 'money')], rows))
        return sections, [(_('Customers'), len(sections)), (_('Orders'), len(orders))]

    # ---------------------------------------------------------------- 11. sales by category
    def _axs_build_category(self):
        orders = self._axs_orders()
        lines = self._axs_lines(orders)
        products = self._axs_products({line['product_id'] for line in lines})
        grouped = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0, 0.0, 0.0]))
        for line in lines:
            item = grouped[products[line['product_id']]['categ']][line['product_id']]
            item[0] += line['qty']
            item[1] += line['untaxed']
            item[2] += line['tax']
            item[3] += line['total']
        sections, summary = [], []
        for categ in sorted(grouped):
            rows = [([products[p]['name'], products[p]['uom'], v[0], v[1] / v[0] if v[0] else 0.0, v[1], v[2], v[3]],
                     None) for p, v in sorted(grouped[categ].items(), key=lambda kv: -kv[1][1])]
            sections.append(self._axs_section(categ, [
                (_('Product'), 'text'), (_('Unit'), 'text'), (_('Quantity'), 'qty'), (_('Average Price'), 'money'),
                (_('Untaxed'), 'money'), (_('Taxes'), 'money'), (_('Total'), 'money')], rows))
            summary.append((categ, self._axs_fmt(sum(v[1] for v in grouped[categ].values()), 'money')))
        return sections, summary
