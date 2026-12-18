"""Isolated test network only. Read the committed response, drop it once."""

import asyncio
import httpx

drop = False


async def proxy(reader, writer):
    global drop
    try:
        method, path, _ = (await reader.readline()).decode().split()
        headers = {}
        while (line := await reader.readline()).strip():
            k, v = line.decode().split(":", 1)
            headers[k.lower()] = v.strip()
        body = await reader.readexactly(int(headers.get("content-length", "0")))
        if path == "/arm":
            drop = True
            code, data = 200, b"{}"
        else:
            headers.pop("host", None)
            async with httpx.AsyncClient() as client:
                res = await client.request(
                    method, "http://domain:8001" + path, headers=headers, content=body
                )
            if drop and method == "POST" and path == "/tickets" and res.is_success:
                drop = False
                return
            code, data = res.status_code, res.content
        writer.write(
            f"HTTP/1.1 {code} Response\r\nContent-Type: application/json\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
            + data
        )
        await writer.drain()
    finally:
        writer.close()


async def main():
    async with await asyncio.start_server(proxy, "0.0.0.0", 8082) as server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
