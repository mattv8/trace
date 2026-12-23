# Analog input diagnostic

This standalone PlatformIO project is an emulator diagnostic, not product
firmware or evidence about physical hardware.

Every 100 ms it reads GPIO34 with `analogReadMilliVolts`, prints
`LAB_ANALOG <millivolts> mV HIGH|LOW`, and drives GPIO25 high while the reading
is above 1500 mV. A scenario declares the voltage on GPIO34, for example 1000 mV
at the start and 2000 mV at five seconds; GPIO25 then rises shortly after five
seconds.

The environment `lab-analog-16mb` builds the same application for a module with
16 MiB of flash.
