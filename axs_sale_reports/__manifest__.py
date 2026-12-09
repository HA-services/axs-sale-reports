{
    'name': 'All-in-One Sales Reports Pro | 11 Sales and Invoice Reports, Preview, PDF and Excel',
    'version': '18.0.1.0.0',
    'category': 'Sales/Sales',
    'summary': 'Eleven sales and invoice reports with on-screen preview, PDF and Excel: day-wise product sales, sales '
               'details, salespersons, invoice payments, top customers and products with comparison, customer '
               'analysis, profit, invoice summary, product indent and sales by category.',
    'description': 'Sales and invoice reports by AXSync.',
    'author': 'AXSync',
    'website': 'https://axsync.com',
    'support': 'hunain@axsync.com',
    'license': 'OPL-1',
    'price': 40.0,
    'currency': 'USD',
    'depends': ['sale_management', 'account'],
    'data': [
        'security/ir.model.access.csv',
        'views/sale_report_views.xml',
        'views/sale_report_menus.xml',
        'report/sale_report.xml',
        'report/sale_report_templates.xml',
    ],
    'images': ['static/description/banner.png'],
    'installable': True,
    'application': False,
}
