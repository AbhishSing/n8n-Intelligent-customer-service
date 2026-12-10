"""Real-time language identification and multi-language translation service."""

from collections import OrderedDict
import logging
import re
from typing import Optional

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

# Lightweight multilingual phrase mappings for instant offline/mock translation
_PHRASE_TO_EN: dict[str, str] = {
    "hola": "hello",
    "gracias": "thank you",
    "precio": "pricing",
    "reembolso": "refund",
    "agente": "human agent",
    "ayuda": "help",
    "urgente": "urgent",
    "necesito": "I need",
    "quiero comprar": "I want to buy",
    "bonjour": "hello",
    "merci": "thank you",
    "prix": "pricing",
    "remboursement": "refund",
    "aide": "help",
    "多少钱": "how much does it cost",
    "价格": "pricing",
    "报价": "quote",
    "退款": "refund",
    "人工客服": "human agent",
    "转人工": "transfer to human agent",
    "紧急": "urgent",
    "帮助": "help",
    "你好": "hello",
    "企业版": "enterprise plan",
    "こんにちは": "hello",
    "価格": "pricing",
    "返金": "refund",
    "担当者": "human agent",
    "안녕하세요": "hello",
    "가격": "pricing",
    "환불": "refund",
    "상담원": "human agent",
    "สวัสดี": "hello",
    "ราคา": "pricing",
    "คืนเงิน": "refund",
}

_LANG_LABELS = {
    "en": "English",
    "zh": "Chinese",
    "ja": "Japanese",
    "ko": "Korean",
    "th": "Thai",
    "ar": "Arabic",
    "hi": "Hindi",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
}

_STOPWORDS = {
    "es": {"hola", "quiero", "necesito", "precio", "ayuda", "por", "favor", "gracias", "urgente", "reembolso", "como", "para", "con"},
    "fr": {"bonjour", "merci", "prix", "aide", "besoin", "remboursement", "pour", "avec", "comment", "urgent", "voudrais"},
    "de": {"hallo", "danke", "preis", "hilfe", "brauche", "erstattung", "dringend", "bitte", "wie", "für"},
}


class TranslationService:
    """Detects language and translates inbound/outbound messages with LRU caching."""

    def __init__(self, cache_size: int = 512) -> None:
        self._cache: OrderedDict[tuple[str, str, str], str] = OrderedDict()
        self._cache_size = cache_size

    def detect_language(self, text: str) -> str:
        if not text or not text.strip():
            return "en"

        # Script-based high-accuracy detection
        if re.search(r"[\u3040-\u30ff]", text):
            return "ja"
        if re.search(r"[\uac00-\ud7af]", text):
            return "ko"
        if re.search(r"[\u4e00-\u9fff]", text):
            return "zh"
        if re.search(r"[\u0e00-\u0e7f]", text):
            return "th"
        if re.search(r"[\u0600-\u06ff]", text):
            return "ar"
        if re.search(r"[\u0900-\u097f]", text):
            return "hi"

        # Latin-script language identification via lexical cues + diacritics
        tokens = set(re.findall(r"[a-zA-ZÀ-ÿ]+", text.lower()))
        best_lang = "en"
        best_hits = 0
        for lang, words in _STOPWORDS.items():
            hits = len(tokens & words)
            if hits > best_hits:
                best_hits = hits
                best_lang = lang
        if best_hits >= 1:
            return best_lang
        if re.search(r"[ñáéíóú¿¡]", text.lower()):
            return "es"
        if re.search(r"[äöüß]", text.lower()):
            return "de"
        if re.search(r"[çàèêîôûœ]", text.lower()):
            return "fr"
        return "en"

    async def translate(self, text: str, source_lang: str, target_lang: str) -> str:
        if not text.strip() or source_lang == target_lang:
            return text

        cache_key = (source_lang, target_lang, text)
        if cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            return self._cache[cache_key]

        settings = get_settings()
        translated: Optional[str] = None

        if settings.llm_backend in {"ollama", "vllm"}:
            translated = await self._translate_via_llm(text, source_lang, target_lang)

        if translated is None:
            translated = self._offline_translate(text, source_lang, target_lang)

        self._cache[cache_key] = translated
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return translated

    async def _translate_via_llm(self, text: str, source_lang: str, target_lang: str) -> Optional[str]:
        settings = get_settings()
        src_name = _LANG_LABELS.get(source_lang, source_lang)
        tgt_name = _LANG_LABELS.get(target_lang, target_lang)
        prompt = (
            f"Translate the following customer service message from {src_name} to {tgt_name}. "
            "Output ONLY the translation without explanations:\n\n"
            f"{text}"
        )
        try:
            async with httpx.AsyncClient(timeout=min(settings.llm_timeout_seconds, 2.5)) as client:
                if settings.llm_backend == "ollama":
                    resp = await client.post(
                        f"{settings.llm_base_url.rstrip('/')}/api/generate",
                        json={"model": settings.llm_model, "prompt": prompt, "stream": False},
                    )
                    resp.raise_for_status()
                    return resp.json().get("response", "").strip() or None
                resp = await client.post(
                    f"{settings.llm_base_url.rstrip('/')}/v1/chat/completions",
                    json={
                        "model": settings.llm_model,
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.1,
                    },
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"].strip() or None
        except Exception as exc:
            logger.debug("LLM translation fallback triggered: %s", exc)
            return None

    def _offline_translate(self, text: str, source_lang: str, target_lang: str) -> str:
        if target_lang == "en":
            out = text
            for src_phrase, en_phrase in sorted(_PHRASE_TO_EN.items(), key=lambda x: -len(x[0])):
                if src_phrase in out.lower() or src_phrase in out:
                    out = re.sub(re.escape(src_phrase), f" {en_phrase} ", out, flags=re.IGNORECASE)
            return re.sub(r"\s+", " ", out).strip()

        # When translating English reply back to customer's language in offline/mock mode,
        # prepend a localized greeting tag while preserving exact factual KB details.
        prefixes = {
            "zh": "[中文回复] ",
            "ja": "[日本語返信] ",
            "ko": "[한국어 답변] ",
            "es": "[Respuesta en Español] ",
            "fr": "[Réponse en Français] ",
            "de": "[Antwort auf Deutsch] ",
            "th": "[คำตอบภาษาไทย] ",
        }
        prefix = prefixes.get(target_lang, f"[{target_lang}] ")
        return f"{prefix}{text}" if not text.startswith(prefix) else text


translation_service = TranslationService()
