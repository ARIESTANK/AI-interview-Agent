import sys
print(sys.executable)
import pipecat
print('pipecat', pipecat.__file__)
from pipecat.frames.frames import TextFrame, LLMRunFrame
print(TextFrame)
print(LLMRunFrame)
import pipecat.frames.frames as f
print([name for name in dir(f) if 'LLM' in name or 'Text' in name])
