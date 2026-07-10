#!/usr/bin/env python3
"""
ZeroFriction Deploy CLI
From GitHub repo to public HTTPS URL. Zero browser. Zero friction.
"""

import os
import sys
import json
import subprocess
import time
import argparse
from pathlib import Path
from typing import Optional, Dict, Any

# Config
ZF_CONFIG_DIR = Path.home() / ".zfdeploy"
ZF_CONFIG_FILE = ZF_CONFIG_DIR / "config.json"
ZF_APPS_DIR = Path.home() / ".zfdeploy" / "apps"


def ensure_config():
    """Ensure config directory and file exist."""
    ZF_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    ZF_APPS_DIR.mkdir(parents=True, exist_ok=True)
    
    if not ZF_CONFIG_FILE.exists():
        default_config = {
            "github_token": os.environ.get("GITHUB_TOKEN", ""),
            "cloudflare_tunnel": True,
            "default_domain": "zfdeploy.app",
            "apps": {}
        }
        ZF_CONFIG_FILE.write_text(json.dumps(default_config, indent=2))
        print(f"✅ Created config at {ZF_CONFIG_FILE}")
        print("   Edit it to add your GITHUB_TOKEN")


def load_config() -> Dict[str, Any]:
    """Load configuration."""
    ensure_config()
    return json.loads(ZF_CONFIG_FILE.read_text())


def save_config(config: Dict[str, Any]):
    """Save configuration."""
    ZF_CONFIG_FILE.write_text(json.dumps(config, indent=2))


def get_app_dir(app_name: str) -> Path:
    """Get app directory."""
    return ZF_APPS_DIR / app_name


def clone_repo(repo_url: str, target_dir: Path) -> bool:
    """Clone a GitHub repository."""
    print(f"📥 Cloning {repo_url}...")
    
    # Convert to HTTPS URL if needed
    if repo_url.startswith("github.com/"):
        repo_url = f"https://github.com/{repo_url}"
    if not repo_url.endswith(".git"):
        repo_url += ".git"
    
    try:
        subprocess.run(
            ["git", "clone", "--depth=1", repo_url, str(target_dir)],
            check=True,
            capture_output=True,
            text=True,
            timeout=120
        )
        print(f"✅ Cloned to {target_dir}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Clone failed: {e.stderr}")
        return False


def detect_build_type(app_dir: Path) -> str:
    """Detect the build type based on project files."""
    if (app_dir / "Dockerfile").exists():
        return "dockerfile"
    elif (app_dir / "requirements.txt").exists():
        return "python"
    elif (app_dir / "package.json").exists():
        return "nodejs"
    elif (app_dir / "go.mod").exists():
        return "golang"
    else:
        return "unknown"


def build_docker_image(app_name: str, app_dir: Path, build_type: str) -> bool:
    """Build Docker image."""
    image_name = f"zfdeploy-{app_name}:latest"
    print(f"🔨 Building Docker image: {image_name}")
    
    if build_type == "dockerfile":
        # Use existing Dockerfile
        cmd = ["docker", "build", "-t", image_name, str(app_dir)]
    elif build_type == "python":
        # Generate Dockerfile for Python
        dockerfile_content = """FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
ENV PORT=8080
CMD python main.py
"""
        (app_dir / "Dockerfile.generated").write_text(dockerfile_content)
        cmd = ["docker", "build", "-t", image_name, "-f", str(app_dir / "Dockerfile.generated"), str(app_dir)]
    else:
        print(f"❌ Unsupported build type: {build_type}")
        return False
    
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600)
        print(f"✅ Built: {image_name}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Build failed: {e.stderr}")
        return False


def deploy_container(app_name: str, image_name: str, port: int = 8080) -> bool:
    """Deploy container with Docker Compose."""
    app_dir = get_app_dir(app_name)
    compose_file = app_dir / "docker-compose.zfdeploy.yml"
    
    compose_content = f"""version: '3.8'
services:
  {app_name}:
    image: {image_name}
    container_name: zfdeploy-{app_name}
    restart: unless-stopped
    ports:
      - "127.0.0.1:{port}:{port}"
    environment:
      - PORT={port}
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:{port}/health"]
      interval: 30s
      timeout: 10s
      retries: 3
"""
    
    compose_file.write_text(compose_content)
    print(f"🚀 Deploying container...")
    
    try:
        # Stop existing container if any
        subprocess.run(
            ["docker-compose", "-f", str(compose_file), "down"],
            capture_output=True,
            timeout=30
        )
        
        # Start new container
        subprocess.run(
            ["docker-compose", "-f", str(compose_file), "up", "-d"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60
        )
        
        print(f"✅ Container started on port {port}")
        return True
    except subprocess.CalledProcessError as e:
        print(f"❌ Deploy failed: {e.stderr}")
        return False


def setup_cloudflare_tunnel(app_name: str, port: int) -> Optional[str]:
    """Set up Cloudflare Tunnel for public HTTPS access."""
    print(f"🌐 Setting up Cloudflare Tunnel...")
    
    # Kill existing cloudflared for this app
    subprocess.run(
        ["pkill", "-f", f"cloudflared.*{port}"],
        capture_output=True,
        timeout=10
    )
    time.sleep(1)
    
    # Start cloudflared
    log_file = get_app_dir(app_name) / "cloudflared.log"
    process = subprocess.Popen(
        ["cloudflared", "tunnel", "--url", f"http://localhost:{port}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True
    )
    
    # Save PID
    pid_file = get_app_dir(app_name) / "cloudflared.pid"
    pid_file.write_text(str(process.pid))
    
    # Wait for URL
    print("   Waiting for tunnel URL...")
    for _ in range(20):
        time.sleep(1)
        if log_file.exists():
            content = log_file.read_text()
            import re
            match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', content)
            if match:
                url = match.group(0)
                print(f"✅ Tunnel URL: {url}")
                return url
        
        # Also check process output
        if process.stdout:
            line = process.stdout.readline()
            if line and "trycloudflare.com" in line:
                import re
                match = re.search(r'https://[a-z0-9-]+\.trycloudflare\.com', line)
                if match:
                    url = match.group(0)
                    print(f"✅ Tunnel URL: {url}")
                    return url
    
    print("❌ Failed to get tunnel URL")
    return None


def deploy(repo_url: str, app_name: Optional[str] = None):
    """Main deploy function."""
    print("=" * 60)
    print("🚀 ZeroFriction Deploy")
    print("=" * 60)
    print()
    
    # Derive app name from repo URL
    if not app_name:
        app_name = repo_url.split("/")[-1].replace(".git", "")
    
    print(f"App: {app_name}")
    print(f"Repo: {repo_url}")
    print()
    
    # Clean up existing app directory
    app_dir = get_app_dir(app_name)
    if app_dir.exists():
        print(f"🗑️  Cleaning up existing app directory...")
        subprocess.run(["rm", "-rf", str(app_dir)], check=True)
    
    # Step 1: Clone repo
    if not clone_repo(repo_url, app_dir):
        return False
    
    # Step 2: Detect build type
    build_type = detect_build_type(app_dir)
    print(f"🔍 Detected build type: {build_type}")
    print()
    
    # Step 3: Build Docker image
    image_name = f"zfdeploy-{app_name}:latest"
    if not build_docker_image(app_name, app_dir, build_type):
        return False
    
    # Step 4: Deploy container
    port = 10000 + hash(app_name) % 50000  # Deterministic port based on app name
    if not deploy_container(app_name, image_name, port):
        return False
    
    # Step 5: Set up Cloudflare Tunnel
    time.sleep(2)  # Wait for container to start
    tunnel_url = setup_cloudflare_tunnel(app_name, port)
    if not tunnel_url:
        return False
    
    # Step 6: Save app metadata
    config = load_config()
    config["apps"][app_name] = {
        "repo": repo_url,
        "port": port,
        "url": tunnel_url,
        "deployed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "image": image_name
    }
    save_config(config)
    
    print()
    print("=" * 60)
    print("✅ Deployment Complete!")
    print("=" * 60)
    print()
    print(f"🌐 Public URL: {tunnel_url}")
    print(f"📦 App directory: {app_dir}")
    print(f"🔧 Port: {port}")
    print()
    print("Commands:")
    print(f"  zfdeploy logs {app_name}     # View logs")
    print(f"  zfdeploy status {app_name}   # Check status")
    print(f"  zfdeploy stop {app_name}     # Stop app")
    print()
    
    return True


def logs(app_name: str):
    """Show logs for an app."""
    app_dir = get_app_dir(app_name)
    if not app_dir.exists():
        print(f"❌ App not found: {app_name}")
        return
    
    print(f"📋 Logs for {app_name}:")
    print()
    
    # Container logs
    subprocess.run(
        ["docker", "logs", "-f", f"zfdeploy-{app_name}"],
        timeout=10
    )


def status(app_name: Optional[str] = None):
    """Show status of apps."""
    config = load_config()
    
    if app_name:
        if app_name not in config["apps"]:
            print(f"❌ App not found: {app_name}")
            return
        apps = {app_name: config["apps"][app_name]}
    else:
        apps = config["apps"]
    
    if not apps:
        print("No apps deployed yet.")
        return
    
    print("=" * 60)
    print("📊 ZeroFriction Apps")
    print("=" * 60)
    print()
    
    for name, info in apps.items():
        print(f"App: {name}")
        print(f"  URL: {info['url']}")
        print(f"  Port: {info['port']}")
        print(f"  Repo: {info['repo']}")
        print(f"  Deployed: {info['deployed_at']}")
        
        # Check if container is running
        result = subprocess.run(
            ["docker", "inspect", "-f", "{{.State.Running}}", f"zfdeploy-{name}"],
            capture_output=True,
            text=True
        )
        running = result.stdout.strip() == "true"
        print(f"  Status: {'🟢 Running' if running else '🔴 Stopped'}")
        print()


def stop(app_name: str):
    """Stop an app."""
    app_dir = get_app_dir(app_name)
    compose_file = app_dir / "docker-compose.zfdeploy.yml"
    
    if not compose_file.exists():
        print(f"❌ App not found: {app_name}")
        return
    
    print(f"🛑 Stopping {app_name}...")
    
    # Stop container
    subprocess.run(
        ["docker-compose", "-f", str(compose_file), "down"],
        capture_output=True,
        timeout=30
    )
    
    # Stop cloudflared
    pid_file = app_dir / "cloudflared.pid"
    if pid_file.exists():
        pid = int(pid_file.read_text())
        try:
            subprocess.run(["kill", str(pid)], capture_output=True, timeout=10)
        except:
            pass
    
    print(f"✅ Stopped {app_name}")


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="ZeroFriction Deploy - From GitHub to HTTPS in one command"
    )
    
    subparsers = parser.add_subparsers(dest="command", help="Command")
    
    # deploy
    deploy_parser = subparsers.add_parser("deploy", help="Deploy a GitHub repository")
    deploy_parser.add_argument("repo", help="GitHub repository URL or owner/repo")
    deploy_parser.add_argument("--name", help="App name (defaults to repo name)")
    
    # logs
    logs_parser = subparsers.add_parser("logs", help="Show app logs")
    logs_parser.add_argument("app_name", help="App name")
    
    # status
    status_parser = subparsers.add_parser("status", help="Show app status")
    status_parser.add_argument("app_name", nargs="?", help="App name (optional)")
    
    # stop
    stop_parser = subparsers.add_parser("stop", help="Stop an app")
    stop_parser.add_argument("app_name", help="App name")
    
    args = parser.parse_args()
    
    if args.command == "deploy":
        deploy(args.repo, args.name)
    elif args.command == "logs":
        logs(args.app_name)
    elif args.command == "status":
        status(args.app_name)
    elif args.command == "stop":
        stop(args.app_name)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
