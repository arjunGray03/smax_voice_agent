#!/usr/bin/env python3
"""One-time script to create the first admin user."""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from app.services.auth import create_user, get_user_by_email


async def main():
    parser = argparse.ArgumentParser(description="Create initial admin user")
    parser.add_argument("--email", required=True, help="Admin email address")
    parser.add_argument("--name", required=True, help="Admin display name")
    parser.add_argument("--password", required=True, help="Initial password")
    args = parser.parse_args()

    existing = await get_user_by_email(args.email)
    if existing:
        print(f"User {args.email} already exists — nothing changed.")
        return

    user = await create_user(args.email, args.name, args.password, "admin", "seed")
    print(f"Admin created: {user['email']}  (id: {user['_id']})")


if __name__ == "__main__":
    asyncio.run(main())
