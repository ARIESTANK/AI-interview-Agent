"""PrepVoice — Pipecat + Gemini Live pre-interview voice bot."""

import os

from dotenv import load_dotenv
from loguru import logger
from pipecat.frames.frames import LLMRunFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import LLMContextAggregatorPair
from pipecat.processors.frameworks.rtvi import RTVIProcessor
from pipecat.runner.types import RunnerArguments
from pipecat.runner.utils import create_transport
from pipecat.services.google.gemini_live.llm import GeminiLiveLLMService
from pipecat.transports.base_transport import BaseTransport, TransportParams

from interview_prompts import get_field_config
from scoring import score_interview

load_dotenv(override=True)

# Free-tier Gemini Live native audio model
GEMINI_MODEL = os.getenv(
    "GEMINI_MODEL",
    "gemini-2.5-flash-native-audio-preview-12-2025",
)
GEMINI_VOICE = os.getenv("GEMINI_VOICE", "Kore")


def _extract_field(runner_args: RunnerArguments) -> str | None:
    """Pull the requested interview field out of the client's connect payload.

    Accepts several key names so this works whether the client sends
    `field`, `interviewField`, or the React UI's `interview_type`, and
    whether the runner nests the client's requestData under a `body` key.
    """
    body = getattr(runner_args, "body", None) or {}
    if not isinstance(body, dict):
        return None

    nested = body.get("body")
    payload = nested if isinstance(nested, dict) else body

    for key in ("field", "interviewField", "interview_type", "interviewType"):
        value = payload.get(key)
        if value:
            return value
    return None


async def run_bot(
    transport: BaseTransport,
    runner_args: RunnerArguments,
    field: str | None = None,
):
    field_key, config = get_field_config(field)
    logger.info(f"Starting PrepVoice interview for field={field_key}")

    model_name = GEMINI_MODEL if GEMINI_MODEL.startswith("models/") else f"models/{GEMINI_MODEL}"
    llm = GeminiLiveLLMService(
        api_key=os.getenv("GOOGLE_API_KEY"),
        settings=GeminiLiveLLMService.Settings(
            model=model_name,
            voice=GEMINI_VOICE,
            system_instruction=config["system_instruction"],
        ),
    )

    context = LLMContext(
        [
            {
                "role": "system",
                "content": config["system_instruction"],
            },
            {
                "role": "user",
                "content": config["kickoff"],
            },
        ]
    )
    user_aggregator, assistant_aggregator = LLMContextAggregatorPair(context)

    # RTVIProcessor is what turns pipeline frames into the RTVI protocol
    # messages the React client listens for: BotStartedSpeaking /
    # BotStoppedSpeaking, BotTranscript / UserTranscript, and the
    # client-ready / bot-ready handshake. Without this, the client's
    # RTVI event hooks never fire even though audio is flowing fine.
    rtvi = RTVIProcessor(transport=transport)

    pipeline = Pipeline(
        [
            transport.input(),
            rtvi,
            user_aggregator,
            llm,
            transport.output(),
            assistant_aggregator,
        ]
    )

    # Client sends {"type": "request_score"} over the RTVI data channel when
    # the user clicks "End Interview". We read back whatever's accumulated
    # in `context` (the same LLMContext the aggregators have been building
    # up all call), score it, and send the result back as a server message.
    @rtvi.event_handler("on_client_message")
    async def on_client_message(rtvi, message):
        msg_type = getattr(message, "type", None) or (
            message.get("type") if isinstance(message, dict) else None
        )
        logger.info(f"CLIENT MESSAGE: {message}")

        if msg_type != "request_score":
            return

        logger.info("Scoring interview on client request")
        result = await score_interview(config["label"], context.messages)
        await rtvi.send_server_message({"type": "interview_score", "data": result})

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
        observers=[rtvi.create_rtvi_observer()],
        idle_timeout_secs=getattr(runner_args, "pipeline_idle_timeout_secs", None),
    )

    # Kickoff fires as soon as the WebRTC connection is established
    # (matches steps 5->6: client connected -> queue LLMRunFrame()).
    @transport.event_handler("on_client_connected")
    async def on_client_connected(transport, client):
        logger.info("Client connected — starting interview kickoff")
        await rtvi.set_bot_ready()
        await task.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(transport, client):
        logger.info("Client disconnected")
        await task.cancel()

    runner = PipelineRunner(handle_sigint=runner_args.handle_sigint)
    await runner.run(task)


async def bot(runner_args: RunnerArguments):
    """Entry point used by the Pipecat development runner / Pipecat Cloud."""
    field = _extract_field(runner_args)

    transport_params: dict = {
        "webrtc": lambda: TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            vad_enabled=True,
        ),
    }

    # Optional Daily transport if the extra is installed
    try:
        from pipecat.transports.daily.transport import DailyParams

        transport_params["daily"] = lambda: DailyParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
        )
    except ImportError:
        logger.debug("Daily transport not installed — using WebRTC only")

    transport = await create_transport(runner_args, transport_params)
    await run_bot(transport, runner_args, field=field)


if __name__ == "__main__":
    from pipecat.runner.run import main

    main()
