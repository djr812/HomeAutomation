import asyncio
import getpass
import json
from pathlib import Path
from ring_doorbell import Auth, AuthenticationError, Requires2FAError, Ring

USER_AGENT = "CasaRogersHA-1.0"
TOKEN_FILE = Path("data/ring_token.json")


def token_updated(token: dict) -> None:
    TOKEN_FILE.write_text(json.dumps(token, indent=2))
    TOKEN_FILE.chmod(0o600)


async def do_auth() -> Auth:
    username = input("Ring email: ").strip()
    password = getpass.getpass("Ring password: ")
    auth = Auth(USER_AGENT, None, token_updated)
    try:
        await auth.async_fetch_token(username, password)
    except Requires2FAError:
        otp = input("2FA code: ").strip()
        await auth.async_fetch_token(username, password, otp)
    return auth


async def main() -> None:
    auth = None
    try:
        if TOKEN_FILE.is_file():
            auth = Auth(USER_AGENT, json.loads(TOKEN_FILE.read_text()), token_updated)
            ring = Ring(auth)
            try:
                await ring.async_create_session()
            except AuthenticationError:
                await auth.async_close()
                auth = await do_auth()
                ring = Ring(auth)
        else:
            auth = await do_auth()
            ring = Ring(auth)

        await ring.async_update_data()
        devices = ring.devices()
        all_devs = list(devices["doorbots"]) + list(devices["stickup_cams"]) + list(devices["chimes"])
        for dev in all_devs:
            await dev.async_update_health_data()
            try:
                batt = f"{dev.battery_life}%"
            except NotImplementedError:
                batt = "Mains"
            print(
                f"Name: {dev.name} | Family: {dev.family} | "
                f"Battery: {batt} | "
                f"Wi-Fi RSSI: {dev.wifi_signal_strength} ({dev.wifi_signal_category})"
            )
    finally:
        if auth is not None:
            await auth.async_close()


if __name__ == "__main__":
    asyncio.run(main())
