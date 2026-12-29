"""
What every image provider's caller shares, so the code above them never needs to know which provider is active.

Attributes:
    CHARACTER_WIDTH: int - Width of character generation images.
    CHARACTER_HEIGHT: int - Height of character generation images.
    BACKGROUND_WIDTH: int - Width of background generation images.
    BACKGROUND_HEIGHT: int - Height of background generation images.
"""

# A portrait-style aspect ratio is the most natural for a single character
CHARACTER_WIDTH = 640
CHARACTER_HEIGHT = 2048

# A square aspect ratio is what we expect from a storyboard shot
BACKGROUND_WIDTH = 1024
BACKGROUND_HEIGHT = 1024

class RequestRejectedError(RuntimeError):
    """
    Raised when the image provider keeps rejecting a request (that isn't a content refusal) after every retry -- eg:- Together AI's "Inference error occurred" on image edits. It's that one image that can't be drawn just now, so it fails alone rather than holding up the rest of a job.
    """

class ContentRefusedError(RuntimeError):
    """
    Raised when the image provider refuses a prompt under its safety policy. This never succeeds on a retry -- the text has to change.
    """