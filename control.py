import socket
import json
import sys
import termios
import tty

# --- CONFIG ---
HOST = "127.0.0.1"
PORT = 6060
SPEED = 70
DURATION = 0.2

# --- SETUP UDP SOCKET (persistent) ---
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

# --- KEYBOARD INPUT (no Enter needed) ---
def get_key():
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        key = sys.stdin.read(1)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)
    return key

print("Press keys (f, e, etc). Press 'q' to quit.")

while True:
    key = get_key()

    if key == 'k':
        print("\nExiting...")
        break

    # Build message
    data = {
        "dir": key,
        "speed": SPEED,
        "duration": DURATION
    }

    message = json.dumps(data).encode()

    # Send via UDP
    sock.sendto(message, (HOST, PORT))

    print(f"Sent: {data}")