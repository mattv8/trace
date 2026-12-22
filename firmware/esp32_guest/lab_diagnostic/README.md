# GPIO feedback diagnostic

This standalone PlatformIO project is an emulator diagnostic, not product
firmware or evidence about physical hardware. It does not change the default
pulse acceptance fixture.

After configuring the pins and driving GPIO25 low, it allows one second for
feedback to settle and requires both GPIO27 and GPIO32 to read low before
`LAB_DIAGNOSTIC READY`. Otherwise it emits `FAIL INITIAL_INPUT_HIGH`.
It then waits up to 10 seconds for GPIO27 to read high, drives GPIO25
high, and waits up to two seconds to read GPIO32 high directly from the ESP32
GPIO input registers. It then drives GPIO25 low and emits
`LAB_DIAGNOSTIC PASS OUTPUT_LOW`. Timeouts emit `LAB_DIAGNOSTIC FAIL` with
the failing stage; the feedback timeout also drives GPIO25 low. A pass requires
both the serial marker and the observed GPIO25 output transitions.

For the lab protocol use the following example, with a virtual run bound longer
than 12 seconds:

```text
P 27 0
P 32 0
F 25 32 200000000 0
I 5000000000 27 1
```

The stimulus is at five seconds from power-on, not five seconds from setup.
The contact delay is 200 ms. Confirm `READY` precedes the stimulus in the
target emulator; boot timing varies. The marker and output trace demonstrate
guest behavior, not electrical timing.
