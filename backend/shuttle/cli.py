import argparse
import getpass
import subprocess


def main():
    parser = argparse.ArgumentParser(description="Shuttle 本机仓库工作台")
    parser.add_argument(
        "action", choices=["serve", "github-login"], default="serve", nargs="?"
    )
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.action == "github-login":
        username = input("GitHub 用户名：").strip()
        token = getpass.getpass("GitHub 仓库访问令牌：").strip()
        if not username or not token or any(c in username + token for c in "\r\n\0"):
            parser.error("用户名或令牌无效")
        subprocess.run(
            ["git", "credential-osxkeychain", "store"],
            input=f"protocol=https\nhost=github.com\nusername={username}\npassword={token}\n\n",
            text=True,
            check=True,
        )
        return
    import uvicorn

    uvicorn.run(
        "shuttle.app:create_app", factory=True, host="127.0.0.1", port=args.port
    )


if __name__ == "__main__":
    main()
