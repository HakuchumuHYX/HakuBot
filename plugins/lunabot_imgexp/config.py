from core.settings import ConfigModel, load_config


class Config(ConfigModel):
    saucenao_apikey: str
    # 没配就跳过 GoogleLens 搜索
    serp_apikey: str
    proxy: str | None
    watermark_text: str


config = load_config("lunabot_imgexp", Config)
