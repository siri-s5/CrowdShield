#!/usr/bin/env python3
"""
Stampede Detector - Unified Launcher
Starts backend and opens dashboard in one command
"""

import subprocess
import webbrowser
import time
import sys
import os

def main():
    print("\n" + "="*60)
    print("  STAMPEDE DETECTOR - Starting System")
    print("="*60 + "\n")
    
    # Start Flask backend
    print("[INFO] Starting backend server...")
    try:
        # Start the stampede_detector.py in background
        process = subprocess.Popen(
            [sys.executable, "stampede_detector.py"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL
        )
    except Exception as e:
        print(f"[ERROR] Failed to start backend: {e}")
        return 1
    
    # Wait for server to initialize
    print("[INFO] Waiting for server to initialize...")
    time.sleep(3)
    
    # Open dashboard in browser
    print("[INFO] Opening dashboard in browser...")
    webbrowser.open("http://127.0.0.1:5000")
    
    # Display success message
    print("\n" + "="*60)
    print("  ✓ System Started Successfully!")
    print("  Dashboard: http://127.0.0.1:5000")
    print("  Press Ctrl+C to stop the system")
    print("="*60 + "\n")
    
    # Keep the launcher running
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n[INFO] Stopping system...")
        process.terminate()
        process.wait(timeout=5)
        print("[INFO] System stopped.")
        return 0

if __name__ == "__main__":
    sys.exit(main())
