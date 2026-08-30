"""Break-glass administrative access recovery CLI for gh-dynamic-runners.

Allows an authorized operator with direct host or container shell access to recover
an administrator account when passwords have expired and SMTP is unavailable.

Usage:
    python -m app.admin_recovery [--username <admin_username>] [--yes] [--list]

Security:
    - Only operates against existing admin accounts.
    - Generates a cryptographically random temporary password.
    - Hashes password using standard PBKDF2-SHA256.
    - Sets force_reset=true so the password must be replaced immediately upon login.
    - Invalidates all existing active sessions for that user.
    - Writes an audit log record for the recovery action (without secrets).
    - Never stores plaintext passwords, logs them, or returns them via API.
"""
import argparse
import secrets
import string
import sys
from typing import Optional

from app import database
from app.platform_config import logger


def generate_temp_password(length: int = 20) -> str:
    """Generates a high-entropy temporary password containing mixed chars."""
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    # Ensure at least one upper, lower, digit, and symbol
    pwd = [
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*()-_=+"),
    ]
    pwd += [secrets.choice(alphabet) for _ in range(length - 4)]
    secrets.SystemRandom().shuffle(pwd)
    return "".join(pwd)


def list_admin_accounts() -> list:
    """Returns all admin usernames."""
    users = database.list_users()
    return [u for u in users if u.get("role") == "admin"]


def recover_admin_account(
    username: str,
    temp_password: Optional[str] = None,
    expiry_seconds: int = 3600,
    actor: str = "local_admin_recovery",
) -> dict:
    """Performs emergency break-glass recovery for an administrator account.
    
    Returns a dict containing:
        success: bool
        username: str
        temp_password: str (only returned here for one-time display to operator)
        error: Optional[str]
    """
    if not database.available():
        return {"success": False, "error": "Database is unavailable or not configured."}

    user = database.get_user_by_username_or_email(username)
    if not user:
        return {"success": False, "error": f"Account '{username}' does not exist."}

    if user.get("role") != "admin":
        return {
            "success": False,
            "error": f"Account '{username}' has role '{user.get('role')}'. Break-glass recovery is permitted only for administrators.",
        }

    pwd = temp_password or generate_temp_password(20)

    # 1. Update user password hash, set force_reset=True, set password_expires_at to 1 hour
    success = database.set_user_password(
        username=user["username"],
        new_password=pwd,
        force_reset=True,
        expires_in_seconds=expiry_seconds,
    )
    if not success:
        return {"success": False, "error": "Failed to update user password in database."}

    # 2. Invalidate all active sessions for this user
    invalidated_sessions = database.delete_sessions_for_user(user["username"])

    # 3. Create audit log entry (NO secrets)
    database.audit(
        actor=actor,
        action="break_glass_admin_recovery",
        target=user["username"],
        detail={
            "role": user.get("role"),
            "force_reset": True,
            "expiry_seconds": expiry_seconds,
            "sessions_invalidated": invalidated_sessions,
        },
    )

    logger.warning(
        "admin_break_glass_recovery_executed",
        extra={
            "component": "auth_recovery",
            "target_user": user["username"],
            "actor": actor,
            "sessions_invalidated": invalidated_sessions,
        },
    )

    return {
        "success": True,
        "username": user["username"],
        "temp_password": pwd,
        "sessions_invalidated": invalidated_sessions,
        "expires_in_seconds": expiry_seconds,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Dynamic Runners - Break-Glass Local Administrator Recovery CLI"
    )
    parser.add_argument(
        "--username",
        "-u",
        help="Administrator username to recover. If omitted and only one admin exists, it is selected automatically.",
    )
    parser.add_argument(
        "--list",
        "-l",
        action="store_true",
        help="List existing administrator usernames and exit.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Confirm password reset non-interactively without prompt.",
    )
    args = parser.parse_args()

    if not database.available():
        print("[-] Error: Database is unavailable. Check DATABASE_URL or database container.", file=sys.stderr)
        sys.exit(1)

    admins = list_admin_accounts()
    if not admins:
        print("[-] Error: No administrator accounts found in database. Bootstrap is required.", file=sys.stderr)
        sys.exit(1)

    if args.list:
        print("[+] Administrator accounts:")
        for a in admins:
            status = "ACTIVE" if a.get("is_active") else "DISABLED"
            exp = a.get("password_expires_at") or "none"
            print(f"    - Username: {a['username']} (Email: {a.get('email') or 'none'}, Status: {status}, Expires: {exp})")
        sys.exit(0)

    target_username = args.username
    if not target_username:
        if len(admins) == 1:
            target_username = admins[0]["username"]
        else:
            print("[!] Multiple administrator accounts found. Please specify --username:", file=sys.stderr)
            for a in admins:
                print(f"    - {a['username']}", file=sys.stderr)
            sys.exit(1)

    # Confirmation
    if not args.yes:
        print(f"==================================================================")
        print(f" BREAK-GLASS RECOVERY: Reset temporary password for admin '{target_username}'")
        print(f"==================================================================")
        print(f"This will:")
        print(f"  1. Generate a temporary password with a 1-hour expiration.")
        print(f"  2. Invalidate all currently active sessions for '{target_username}'.")
        print(f"  3. Require an immediate password change upon sign-in.")
        print(f"  4. Record an administrative audit event.")
        print()
        response = input("Are you sure you wish to proceed? [y/N]: ").strip().lower()
        if response not in ("y", "yes"):
            print("[-] Recovery cancelled.")
            sys.exit(0)

    result = recover_admin_account(target_username)
    if not result.get("success"):
        print(f"[-] Recovery failed: {result.get('error')}", file=sys.stderr)
        sys.exit(1)

    print()
    print("==================================================================")
    print(" [✓] BREAK-GLASS RECOVERY SUCCESSFUL")
    print("==================================================================")
    print(f" Target Administrator : {result['username']}")
    print(f" Temporary Password   : {result['temp_password']}")
    print(f" Validity             : 1 hour ({result['expires_in_seconds']} seconds)")
    print(f" Forced Password Reset: ENABLED (User MUST change password on sign-in)")
    print(f" Active Sessions Reaped: {result['sessions_invalidated']}")
    print("==================================================================")
    print(" IMPORTANT:")
    print("   1. Sign in at https://gha.winfosolutions.com (or local UI).")
    print("   2. Update your password immediately when prompted.")
    print("   3. This temporary password will NOT be shown again and was not saved in plaintext.")
    print("==================================================================")
    print()


if __name__ == "__main__":
    main()
