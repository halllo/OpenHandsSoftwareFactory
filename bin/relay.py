"""Runs in the relay container, the agents' only way out: forwards one port to the gateway on the Mac."""

import asyncio
import sys


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()
    except OSError:
        writer.close()


async def forward(reader, writer):
    try:
        up_reader, up_writer = await asyncio.open_connection("host.docker.internal", PORT)
    except OSError:
        return writer.close()
    await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
    up_writer.close()
    writer.close()


async def main():
    server = await asyncio.start_server(forward, sys.argv[1], PORT)
    await server.serve_forever()


PORT = int(sys.argv[2])
asyncio.run(main())
