"""Reviewed firmware GPIO identities and target-specific display names."""

STM32F411_MPN = "STM32F411CEU6"
STM32F411_TARGET = "stm32f411ceu6"
RENODE_STM32F4 = "renode-stm32f4"
SCRIPTED_PROFILES = frozenset({"qemu-esp32c6", RENODE_STM32F4})
VARIABLE_SIZE_PROFILES = frozenset({RENODE_STM32F4})
STM32F411CEU6_PADS = {
    "0": "10", "1": "11", "2": "12", "3": "13", "4": "14", "5": "15", "6": "16", "7": "17",
    "8": "29", "9": "30", "10": "31", "11": "32", "12": "33", "13": "34", "14": "37", "15": "38",
    "16": "18", "17": "19", "18": "20", "19": "39", "20": "40", "21": "41", "22": "42", "23": "43",
    "24": "45", "25": "46", "26": "21", "28": "25", "29": "26", "30": "27", "31": "28",
    "45": "2", "46": "3", "47": "4", "112": "5", "113": "6",
}
C6_GPIOS = frozenset({*range(10), *range(12, 24)})
ESP32_GPIOS = frozenset(range(40))


def is_port_named_target(target: str) -> bool:
    return target.startswith(("stm32", "nrf52"))


def format_pin(target: str | None, gpio: int) -> str:
    if target and target.startswith("stm32") and 0 <= gpio < 128:
        return f"P{'ABCDEFGH'[gpio // 16]}{gpio % 16}"
    if target and target.startswith("nrf52") and 0 <= gpio < 64:
        return f"P{gpio // 32}.{gpio % 32:02d}"
    return f"GPIO{gpio}"


def target_gpios(target: str) -> frozenset[int]:
    if target == STM32F411_TARGET:
        return frozenset(int(gpio) for gpio in STM32F411CEU6_PADS)
    if target == "esp32-c6-mini-1-n4":
        return C6_GPIOS
    return ESP32_GPIOS
