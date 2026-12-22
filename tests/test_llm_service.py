import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.services.llm_service import _openai_text_content, _stream_freeai_reply


async def _chunks(*chunks):
    for chunk in chunks:
        yield chunk


class FreeAIResponseTests(unittest.IsolatedAsyncioTestCase):
    def test_extracts_text_from_structured_content(self):
        content = [
            {"type": "text", "text": "Likely "},
            SimpleNamespace(text="safe."),
        ]

        self.assertEqual(_openai_text_content(content), "Likely safe.")

    async def test_retries_empty_stream_as_non_streaming_request(self):
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=AsyncMock(
                        side_effect=[
                            _chunks(
                                SimpleNamespace(
                                    choices=[
                                        SimpleNamespace(delta=SimpleNamespace(content=None))
                                    ]
                                )
                            ),
                            SimpleNamespace(
                                choices=[
                                    SimpleNamespace(
                                        message=SimpleNamespace(content="Recovered response.")
                                    )
                                ]
                            ),
                        ]
                    )
                )
            ),
            close=AsyncMock(),
        )

        with patch("backend.services.llm_service._build_freeai_client", return_value=client):
            result = [
                chunk
                async for chunk in _stream_freeai_reply(
                    [{"role": "user", "content": "Analyze this message"}]
                )
            ]

        self.assertEqual(result, ["Recovered response."])
        self.assertEqual(client.chat.completions.create.await_count, 2)
        self.assertTrue(client.chat.completions.create.await_args_list[0].kwargs["stream"])
        self.assertFalse(client.chat.completions.create.await_args_list[1].kwargs["stream"])
        self.assertEqual(client.chat.completions.create.await_args_list[0].kwargs["max_tokens"], 1024)
        self.assertEqual(client.chat.completions.create.await_args_list[1].kwargs["max_tokens"], 4096)
        client.close.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
