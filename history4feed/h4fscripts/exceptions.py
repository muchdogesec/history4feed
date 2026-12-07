class history4feedException(Exception):
    pass


class HTTPFetchError(history4feedException):
    def __init__(self, url, status_code, reason):
        super().__init__(f"GET Request failed for `{url}`, status: {status_code}, reason: {reason}")
        self.status_code = status_code


class UnknownFeedtypeException(history4feedException):
    pass


class ParseArgumentException(history4feedException):
    pass


class FetchRedirect(history4feedException):
    pass


class ScrapflyError(Exception):
    def __str__(self):
        return f"ScrapflyError({super().__str__()})"
