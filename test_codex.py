
import asyncio
import json
import os


async def main():
    process = await asyncio.create_subprocess_exec(
        "codex",
        "app-server",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        # Inherit stderr so errors remain visible.
        stderr=None,
    )

    async def send(message):
        data = json.dumps(message) + "\n"
        process.stdin.write(data.encode())
        await process.stdin.drain()

    async def read_response(request_id):
        while True:
            line = await process.stdout.readline()
            if not line:
                raise RuntimeError("Codex App Server closed unexpectedly")

            message = json.loads(line)
            if message.get("id") == request_id:
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message["result"]

    try:
        # Initialize connection
        await send({
            "method": "initialize",
            "id": 1,
            "params": {
                "clientInfo": {
                    "name": "discord_codex_bot",
                    "title": "Discord Codex Bot",
                    "version": "0.1.0",
                }
            },
        })

        await read_response(1)
        await send({"method": "initialized", "params": {}})
        print("Connected to Codex App Server!")

        # Create a conversation
        await send({
            "method": "thread/start",
            "id": 2,
            "params": {},
        })

        result = await read_response(2)
        thread_id = result["thread"]["id"]
        print("Thread created:", thread_id)

        # Send a test prompt
        await send({
            "method": "turn/start",
            "id": 3,
            "params": {
                "threadId": thread_id,
                "input": [{
                    "type": "text",
                    "text": "Reply with: Hello from Discord integration!",
                }],
            },
        })

        await read_response(3)
        print("\nCodex response:")

        # Read streaming events
        while True:
            line = await process.stdout.readline()
            if not line:
                break

            event = json.loads(line)

            if event.get("method") == "item/agentMessage/delta":
                delta = event.get("params", {}).get("delta", "")
                print(delta, end="", flush=True)

            if event.get("method") == "turn/completed":
                print("\n\nCodex finished.")
                break

    finally:
        process.terminate()
        await process.wait()


if __name__ == "__main__":
    asyncio.run(main())
