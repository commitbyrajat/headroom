"""Populate the persistent model cache before the offline gateway starts."""

from __future__ import annotations


def main():
    from headroom.transforms.kompress_compressor import KompressCompressor

    compressor = KompressCompressor()
    backend = compressor.preload(allow_download=True)
    if not backend:
        raise RuntimeError("Kompress model preparation failed")
    if compressor._canary_thread is not None:
        compressor._canary_thread.join(timeout=30)
    print(f"Kompress model cache prepared; backend={backend}", flush=True)
    from .config import env_bool

    if env_bool("HEADROOM_MEMORY_ENABLED"):
        import asyncio

        from headroom.memory.adapters.embedders import OnnxLocalEmbedder

        async def prepare_memory():
            embedder = OnnxLocalEmbedder()
            await embedder.embed("Headroom memory preparation")
            await embedder.close()

        asyncio.run(prepare_memory())
        print("Memory embedding model cache prepared; backend=onnx", flush=True)


if __name__ == "__main__":
    main()
