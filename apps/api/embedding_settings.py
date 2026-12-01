from fastapi import HTTPException

from agent.embedding_settings import EmbeddingConfiguration


def register_embedding_settings(app, settings):
    @app.get("/settings/embedding")
    def embedding_status():
        return settings.status()

    @app.post("/settings/embedding/test")
    def test_embedding(configuration: EmbeddingConfiguration):
        try:
            dimensions = settings.probe(configuration)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(502, str(error)) from None
        return {"ok": True, "dimensions": dimensions}

    @app.put("/settings/embedding")
    def save_embedding(configuration: EmbeddingConfiguration):
        if settings.environment_managed:
            raise HTTPException(409, "当前由环境变量配置检索；取消该启动配置后再从工作台设置。")
        try:
            return settings.save(configuration)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        except RuntimeError as error:
            raise HTTPException(502, str(error)) from None
        except OSError:
            raise HTTPException(500, "无法加密或保存 Embedding 配置；原配置保持不变。") from None



    @app.delete("/settings/embedding")
    def forget_embedding():
        if settings.environment_managed:
            raise HTTPException(409, "当前由环境变量配置检索；取消该启动配置后再从工作台设置。")
        try:
            return settings.forget()
        except OSError:
            raise HTTPException(500, "无法清除已存配置；原检索保持不变。") from None
