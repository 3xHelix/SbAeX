"""aex-ctl: user-space controls for the Creative Sound Blaster AE-X (USB 041e:32b6).

The card-side settings that Creative's Windows driver keeps on the card itself
(DAC digital filter, rear jack, input 3 source and mic jack mode, DSD mode), sent
as the same EP0 control transfers Windows sends, plus the Headphone Gain curve, the
Line-Out volume mapping and a save/restore of the settings the card forgets over S3.
"""

__version__ = "0.2.0"

VENDOR_ID = 0x041E
PRODUCT_ID = 0x32B6
