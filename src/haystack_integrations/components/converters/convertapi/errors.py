# SPDX-FileCopyrightText: 2026-present UAB ConvertAPI <support@convertapi.com>
#
# SPDX-License-Identifier: Apache-2.0


class ConvertAPIError(Exception):
    """
    Raised when ConvertAPI cannot convert a source or cannot be reached.

    The message says which source failed and why, using ConvertAPI's own error message where there is one.
    It never contains the API token.
    """

    def __init__(self, message: str, *, status_code: int | None = None, code: int | None = None) -> None:
        """
        Create the error.

        :param message: A description of the failure.
        :param status_code: The HTTP status code of ConvertAPI's response, or `None` if there was no response.
        :param code: ConvertAPI's error code from the response body (for example `4000` for invalid parameters),
            or `None` if the response had none.
        """
        super().__init__(message)
        self.status_code = status_code
        self.code = code
