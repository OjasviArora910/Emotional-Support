from locust import HttpUser, between, task


class BuddyUser(HttpUser):
    wait_time = between(8, 12)

    @task
    def quick_chat(self):
        with self.client.post(
            "/chat",
            json={
                "mode": "quick",
                "message": "I feel overwhelmed. Help me plan my evening.",
            },
            name="Quick Chat",
            timeout=40,
            catch_response=True,
        ) as response:
            if response.status_code == 429:
                response.failure("rate_limited")
                return

            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")
                return

            try:
                reply = response.json().get("reply")
            except (ValueError, AttributeError):
                response.failure("invalid response body")
                return

            if not isinstance(reply, str) or not reply.strip():
                response.failure("missing reply")
            elif "too many messages" in reply.lower():
                response.failure("rate_limited")