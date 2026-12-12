#!/usr/bin/env python
"""Create an isolated development account (Beta.2 P0-4).

This is the only non-owner path that creates an account with a password already set, and it
is deliberately a local CLI rather than an HTTP route:

* it must be run on the machine that owns the data directory;
* it refuses to run when ``APP_ENV=production``;
* it refuses to touch a data directory that looks like a production deployment unless
  ``RFQ_ALLOW_DEV_ACCOUNTS=1`` is set explicitly, and prints a loud banner.

Usage:
  python tools/create-account.py --data-dir E:/ux/ui/rfq-dev-data \
      --email qa@example.invalid --name "QA User" --role member --password 'correct horse battery'
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ai_bridge.authn import Authn  # noqa: E402
from ai_bridge.store import BridgeError, Store  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description='Create a development-only RFQ Desk account')
    parser.add_argument('--data-dir', required=True)
    parser.add_argument('--email', required=True)
    parser.add_argument('--name', required=True)
    parser.add_argument('--role', default='member', choices=('owner', 'admin', 'member'))
    parser.add_argument('--password', required=True)
    args = parser.parse_args()

    if os.environ.get('APP_ENV', '').strip().lower() in ('production', 'prod'):
        print('refused: APP_ENV=production; development accounts cannot be created here')
        return 2
    if os.environ.get('RFQ_ALLOW_DEV_ACCOUNTS') != '1':
        print('refused: set RFQ_ALLOW_DEV_ACCOUNTS=1 to confirm this is a development store')
        return 2

    store = Store(Path(args.data_dir))
    authn = Authn(store)
    account = authn.create_account(args.email, args.name, args.role)
    try:
        authn.activate(account['activation_code'], args.password)
    except BridgeError as failure:
        print('account created but activation failed:', failure)
        return 1
    print('DEVELOPMENT ACCOUNT — NOT A PRODUCTION CREDENTIAL')
    print(f'  id:    {account["id"]}')
    print(f'  email: {account["email"]}')
    print(f'  role:  {account["role"]}')
    print('  password set from --password; no activation code remains valid')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
