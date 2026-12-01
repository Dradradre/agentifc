"""Linux namespace-local loopback bridge to the single mounted model socket."""

import asyncio
import os
import sys


async def relay(reader, writer):
    async def pump(src, dst):
        try:
            while chunk := await src.read(65536):
                dst.write(chunk)
                await dst.drain()
        finally:
            if not dst.is_closing() and dst.can_write_eof():
                dst.write_eof()

    writers = [writer]
    tasks = []
    try:
        peer_reader, peer_writer = await asyncio.open_unix_connection("/run/agentifc.sock")
        writers.append(peer_writer)
        tasks = [
            asyncio.create_task(pump(reader, peer_writer)),
            asyncio.create_task(pump(peer_reader, writer)),
        ]
        await asyncio.gather(*tasks)
    except OSError:
        pass
    finally:
        for task in tasks:
            task.cancel()
        for channel in writers:
            channel.close()
        await asyncio.gather(*tasks, *(w.wait_closed() for w in writers), return_exceptions=True)


async def main():
    server = await asyncio.start_server(relay, "127.0.0.1", int(sys.argv[1]))
    async with server:
        proc = await asyncio.create_subprocess_exec(*sys.argv[2:])
        return await proc.wait()


if __name__ == "__main__":
    os._exit(asyncio.run(main()))
