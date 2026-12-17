# RC.2.1 — Supplier Requests in the engineer dashboard

The supplier-request section is the RFQ dashboard opened on the other register. There is no
second list, board, editor, filter bar or export builder: `/supplier-requests` renders the same
`RfqDashboard` / `RequestTable` / `SupplierRequestForm` / `ExportCenter` components with
`requestType='supplier_request'`.

## Data shape

A supplier request is an RFQ record with two additive fields:

| field | value |
| --- | --- |
| `request_type` | `'supplier_request'` (absent means `'rfq'`) |
| `supplier` | `{company, contactPerson, email, phone, whatsapp, country, website, products, relatedRfq}` |

References are `SR-000123` (`SR-` + six digits), rendered from
`reporting.reference || reference || id`. A local draft keeps its `LOCAL-###` id until the
server assigns the `SR-` reference; nothing is invented client-side.

Each register has its own browser storage key, so the supplier register starts empty instead of
inheriting the RFQ fixtures: `rfq-prototype-requests-v1` / `rfq-prototype-supplier-requests-v1`.

## Service routes the UI calls

Mirror of the RFQ central routes, prefixed with `supplier/` under `/api/ai/central`
(`centralPath()` in `src/features/rfq/request-type.ts`):

| UI call | RFQ path | Supplier path | Tool it must delegate to |
| --- | --- | --- | --- |
| list | `GET central/requests` | `GET central/supplier/requests` | `supplier_request_list` |
| search | (client-side register query) | — | `supplier_request_search` |
| create/update | `POST central/draft` | `POST central/supplier/draft` | `supplier_request_create` / `supplier_request_update` |
| review/approve | `POST central/review` | `POST central/supplier/review` | RFQ review semantics |
| history | `GET central/history/{id}` | `GET central/supplier/history/{id}` | — |
| dispatch | `POST central/dispatch` | `POST central/supplier/dispatch` | — |

## Named validation errors

The client validates the supplier block with the same names the server refuses with, so the
same field is flagged on both sides:

`company_required`, `contact_person_required`, `email_required`, `email_invalid`,
`phone_required`, `phone_invalid`, `country_required`, `website_invalid`, `products_required`,
`related_rfq_unknown`.

Any refusal the server sends back is displayed verbatim (`supplierErrorText` returns an unknown
code unchanged), never re-worded.

## Exports

`master-export.ts` keeps one workbook writer:

* `rfq` — the unchanged twelve `MASTER_COLUMNS`;
* `supplier` — `SUPPLIER_COLUMNS` (company … deadline);
* `combined` — `['Request Type', ...MASTER_COLUMNS]`, with a Request Type filter.

Missing links, deadlines and optional supplier fields are written as `Not provided`.

## Verification

```
./node_modules/.bin/vitest run --config vitest.rfq.config.ts   # 121 tests
./node_modules/.bin/tsc -b                                     # clean
```
