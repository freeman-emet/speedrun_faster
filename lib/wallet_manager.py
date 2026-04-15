#!/usr/bin/env python3
"""
CDP Wallet Manager for ODAB Speedrun
=====================================
Creates, funds, and retrieves per-user CDP Server Wallets on Base mainnet.
Wallet addresses are persisted in wallets.json (same pattern as keys.json).

Requires CDP_API_KEY_ID, CDP_API_KEY_SECRET, CDP_WALLET_SECRET env vars.

Usage:
    python3 lib/wallet_manager.py create --user-id u-abc123 [--fund-usdc 1.0]
    python3 lib/wallet_manager.py get --user-id u-abc123
    python3 lib/wallet_manager.py list
"""

import argparse
import asyncio
import json
import os
import sys

WALLETS_FILE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "wallets.json",
)

NETWORK = "base"


def _load_wallets():
    if os.path.exists(WALLETS_FILE):
        with open(WALLETS_FILE) as f:
            return json.load(f)
    return {}


def _save_wallets(wallets):
    with open(WALLETS_FILE, "w") as f:
        json.dump(wallets, f, indent=2)


async def create_wallet(user_id, fund_usdc=1.0):
    from cdp import CdpClient

    master_name = os.environ.get("CDP_MASTER_ACCOUNT", "speedrun-master")

    async with CdpClient() as cdp:
        user_account = await cdp.evm.get_or_create_account(name=user_id)
        address = user_account.address

        funded_usdc = 0.0

        if fund_usdc > 0:
            master = await cdp.evm.get_or_create_account(name=master_name)
            usdc_amount = int(fund_usdc * 1_000_000)  # 6 decimals
            tx = await master.transfer(
                to=user_account, amount=usdc_amount, token="usdc", network=NETWORK,
            )
            funded_usdc = fund_usdc
            sys.stderr.write(f"  Funded {fund_usdc} USDC -> {address} (tx: {tx})\n")

    wallets = _load_wallets()
    wallets[user_id] = {
        "address": address,
        "network": NETWORK,
        "funded_usdc": funded_usdc,
    }
    _save_wallets(wallets)

    return {"user_id": user_id, "address": address, "funded_usdc": funded_usdc}


async def get_wallet(user_id):
    wallets = _load_wallets()
    if user_id in wallets:
        return {"user_id": user_id, **wallets[user_id]}

    # Try to retrieve from CDP if not in local cache
    if os.environ.get("CDP_API_KEY_ID"):
        from cdp import CdpClient
        try:
            async with CdpClient() as cdp:
                account = await cdp.evm.get_or_create_account(name=user_id)
                entry = {"address": account.address, "network": NETWORK, "funded_usdc": 0}
                wallets[user_id] = entry
                _save_wallets(wallets)
                return {"user_id": user_id, **entry}
        except Exception:
            pass

    return None


def list_wallets():
    return _load_wallets()


def main():
    parser = argparse.ArgumentParser(description="CDP Wallet Manager")
    sub = parser.add_subparsers(dest="command")

    p_create = sub.add_parser("create", help="Create and fund a wallet for a user")
    p_create.add_argument("--user-id", required=True)
    p_create.add_argument("--fund-usdc", type=float, default=1.0)

    p_get = sub.add_parser("get", help="Get wallet for a user")
    p_get.add_argument("--user-id", required=True)

    sub.add_parser("list", help="List all wallets")

    args = parser.parse_args()

    if args.command == "create":
        result = asyncio.run(create_wallet(args.user_id, args.fund_usdc))
        print(json.dumps(result))
    elif args.command == "get":
        result = asyncio.run(get_wallet(args.user_id))
        if result:
            print(json.dumps(result))
        else:
            sys.stderr.write(f"No wallet found for {args.user_id}\n")
            sys.exit(1)
    elif args.command == "list":
        print(json.dumps(list_wallets(), indent=2))
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
