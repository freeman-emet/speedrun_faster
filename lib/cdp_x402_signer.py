#!/usr/bin/env python3
"""
CDP x402 Signer Adapter
========================
Bridges a CDP Server Account to the x402 ClientEvmSigner protocol,
allowing x402 payments to be signed via the CDP API (no local private key).

x402 expects a synchronous signer with:
    - address: str (property)
    - sign_typed_data(domain, types, primary_type, message) -> bytes

CDP provides an async signer returning hex strings. This adapter handles
the async-to-sync bridge and hex-to-bytes conversion.

Usage:
    from cdp import CdpClient
    from lib.cdp_x402_signer import CdpEvmSigner

    cdp = CdpClient()
    signer = CdpEvmSigner(cdp, account_name="u-abc123")
    # Use signer with x402 ExactEvmScheme or manual signing
"""

import asyncio
from typing import Any


class CdpEvmSigner:
    """x402-compatible signer backed by a CDP Server Account."""

    def __init__(self, cdp_client, account_name: str):
        self._cdp = cdp_client
        self._account_name = account_name
        self._address = None
        self._loop = asyncio.new_event_loop()

    @property
    def address(self) -> str:
        if self._address is None:
            account = self._loop.run_until_complete(
                self._cdp.evm.get_or_create_account(name=self._account_name)
            )
            self._address = account.address
        return self._address

    def sign_typed_data(
        self,
        domain: Any,
        types: dict[str, list],
        primary_type: str,
        message: dict[str, Any],
    ) -> bytes:
        from cdp.openapi_client.models.eip712_domain import EIP712Domain

        if isinstance(domain, dict):
            cdp_domain = EIP712Domain(**domain)
        elif hasattr(domain, "name") and not isinstance(domain, EIP712Domain):
            cdp_domain = EIP712Domain(
                name=getattr(domain, "name", None),
                version=getattr(domain, "version", None),
                chainId=getattr(domain, "chain_id", None),
                verifyingContract=getattr(domain, "verifying_contract", None),
                salt=getattr(domain, "salt", None),
            )
        else:
            cdp_domain = domain

        plain_types = {}
        for type_name, fields in types.items():
            plain_fields = []
            for f in fields:
                if isinstance(f, dict):
                    plain_fields.append(f)
                else:
                    plain_fields.append({"name": f.name, "type": f.type})
            plain_types[type_name] = plain_fields

        if "EIP712Domain" not in plain_types:
            domain_fields = []
            if getattr(cdp_domain, "name", None) is not None:
                domain_fields.append({"name": "name", "type": "string"})
            if getattr(cdp_domain, "version", None) is not None:
                domain_fields.append({"name": "version", "type": "string"})
            if getattr(cdp_domain, "chain_id", None) is not None:
                domain_fields.append({"name": "chainId", "type": "uint256"})
            if getattr(cdp_domain, "verifying_contract", None) is not None:
                domain_fields.append({"name": "verifyingContract", "type": "address"})
            if getattr(cdp_domain, "salt", None) is not None:
                domain_fields.append({"name": "salt", "type": "bytes32"})
            plain_types["EIP712Domain"] = domain_fields

        plain_message = {}
        for k, v in message.items():
            if isinstance(v, bytes):
                plain_message[k] = "0x" + v.hex()
            elif isinstance(v, int):
                plain_message[k] = str(v)
            else:
                plain_message[k] = v

        sig_hex = self._loop.run_until_complete(
            self._cdp.evm.sign_typed_data(
                address=self.address,
                domain=cdp_domain,
                types=plain_types,
                primary_type=primary_type,
                message=plain_message,
            )
        )
        return bytes.fromhex(sig_hex.removeprefix("0x"))

    def close(self):
        if not self._loop.is_closed():
            self._loop.close()

    def __del__(self):
        self.close()
