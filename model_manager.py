"""Local, single-user profile management for V3. Never enabled in guest mode."""

from conversations import HistoryError
from model_api import connect, test_connection
from model_profiles import ENV_ID, ProfileStore
from providers.custom import CustomClient, uses_fast_review


class ModelManager:
    def configure_models(self, data_dir, *, enabled=True, prefer_saved=False):
        self.profiles = ProfileStore(data_dir / "model-profiles.json") if enabled else None
        self.custom_id = ""
        self.profile_error = ""
        if self.profiles:
            try:
                saved = self.profiles.listing()
            except ValueError as error:
                # Never overwrite an unreadable legacy file. Built-in providers
                # and the local rehearsal still work without loading it.
                self.profiles = None
                self.profile_error = str(error)
            else:
                if prefer_saved:
                    self.custom_id = saved["default_model_id"]

    def model_config(self, base):
        if not self.profiles:
            return {**base, "model_error": self.profile_error} if self.profile_error else base
        with self.lock:
            profiles = self.profiles.listing()["models"]
            current = {**base, "models_enabled": True, "models": profiles, "custom_id": self.custom_id,
                       "builtin_label": base["provider_label"], "builtin_model": base["model"],
                       "images": True}
            if self.custom_id:
                connection = self.profiles.resolve(self.custom_id)
                profile = connection.profile
                current.update(provider="custom", provider_label=profile.label, model=profile.model,
                               recipient=profile.endpoint, has_key=profile.auth == "none" or bool(connection.key),
                               images=profile.images, fast_review=uses_fast_review(profile))
                current["budget"]["output_tokens"] = min(current["budget"]["output_tokens"], profile.max_tokens)
            return current

    def custom_client(self):
        return CustomClient(self.profiles.resolve(self.custom_id))

    def model_action(self, path, data):
        if not self.profiles:
            raise HistoryError(403, "当前入口不允许修改模型配置。")
        if path in ("/api/models/test", "/api/models/discover"):
            # No session lock around network I/O. The probe uses only its own
            # static test data, and never consumes a pending analysis preview.
            connection = (self.profiles.resolve(ENV_ID) if data.get("id") == ENV_ID else
                          self.profiles.build(data, require_model=path == "/api/models/test"))
            if path == "/api/models/discover":
                return {"models": connect(connection).list_models()}
            return test_connection(connection)
        with self.lock:
            if path == "/api/models/select":
                identifier = data.get("id")
                if identifier != "":
                    if not isinstance(identifier, str):
                        raise ValueError("请选择已有的模型配置。")
                    self.profiles.resolve(identifier)
                self.custom_id = identifier
            elif path == "/api/models/save":
                saved = self.profiles.save(data)
                self.custom_id = saved["selected_id"]
            elif path == "/api/models/remove":
                self.profiles.remove(data)
                if self.custom_id == data["id"]:
                    self.custom_id = ""
            else:
                raise HistoryError(404, "没有该模型操作。")
            self.key_version += 1
            for sid in self.sessions:
                self.previews.invalidate(sid)
            return self.config()
