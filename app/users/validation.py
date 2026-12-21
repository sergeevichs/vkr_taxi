import re


def normalize_phone(value: str) -> str:
    phone = re.sub(r"[ \t-]", "", value)
    match = re.fullmatch(r"(?:\+7|7|8)?(?:\(([0-9]{3})\)|([0-9]{3}))([0-9]{7})", phone)
    if match is None:
        raise ValueError("Неверный номер телефона")
    area, digits, number = match.groups()
    return f"+7{area or digits}{number}"


def normalize_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 100 or "\0" in name:
        raise ValueError("Укажите имя до 100 символов")
    return name
