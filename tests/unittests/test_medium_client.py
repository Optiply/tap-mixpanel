from collections.abc import Generator
from datetime import datetime, timedelta
from unittest import mock

import requests
import requests_mock

import pytest
from pytest import raises
from tap_mixpanel import client
from tap_mixpanel.client import ReadTimeoutError, Server5xxError, MixpanelRateLimitsError
from tests.configuration.fixtures import mixpanel_client


@mock.patch('time.sleep', return_value=None)
def test_request_export_backoff_on_timeout(mock_sleep, mixpanel_client):
    with requests_mock.Mocker() as m:
        m.request('GET', 'http://test.com', exc=requests.exceptions.Timeout('Timeout on request'))

        with raises(ReadTimeoutError) as ex:
            for record in mixpanel_client.request_export('GET', url='http://test.com'):
                pass
        # Assert backoff retry count as expected    
        assert mock_sleep.call_count == client.BACKOFF_MAX_TRIES_REQUEST - 1


@pytest.mark.parametrize(
    'status_code,exception,response_json',
    [
        pytest.param(504, Server5xxError, None, id="Server5xxError"),
    ],
)
@mock.patch('time.sleep', return_value=None)
def test_request_export_backoff_on_remote_timeout(mock_sleep, mixpanel_client, status_code, exception, response_json):
    with requests_mock.Mocker() as m:
        m.request('GET', 'http://test.com', text=None, json=response_json, status_code=status_code)
        result = mixpanel_client.request_export('GET', url='http://test.com')

        with raises(exception) as ex:
            for record in result:
                pass
        # Assert backoff retry count as expected    
        assert mock_sleep.call_count == client.BACKOFF_MAX_TRIES_REQUEST - 1

@mock.patch('time.sleep', return_value=None)
def test_request_backoff_on_timeout(mock_sleep, mixpanel_client):
    with requests_mock.Mocker() as m:
        m.request('GET', 'http://test.com', exc=requests.exceptions.Timeout('Timeout on request'))
        
        with raises(ReadTimeoutError) as ex:
            result = mixpanel_client.request('GET', url='http://test.com')

        # Assert backoff retry count as expected    
        assert mock_sleep.call_count == client.BACKOFF_MAX_TRIES_REQUEST - 1

def test_request_returns_json(mixpanel_client):
    with requests_mock.Mocker() as m:
        m.request('GET', 'http://test.com', json={'a': 'b'})
        result = mixpanel_client.request('GET', url='http://test.com')
        assert result == {'a': 'b'}

def test_request_export_returns_generator(mixpanel_client):
    with requests_mock.Mocker() as m:
        m.request('GET', 'http://test.com', json={'a': 'b'})
        result = mixpanel_client.request_export('GET', url='http://test.com')
        assert isinstance(result, Generator)


@pytest.mark.parametrize('body_status', ['error', 429])
@pytest.mark.parametrize(
    'status_code,exception',
    [
        (400, client.MixpanelBadRequestError),
        (401, client.MixpanelUnauthorizedError),
        (402, client.MixpanelRequestFailedError),
        (403, client.MixpanelForbiddenError),
        (404, client.MixpanelNotFoundError),
        (429, MixpanelRateLimitsError),
        (500, client.MixpanelInternalServiceError),
        (418, client.MixpanelError),
    ],
)
def test_error_classification_uses_http_status(status_code, exception, body_status):
    with requests_mock.Mocker() as m:
        m.get('http://test.com', status_code=status_code,
              json={'error': 'Request rejected', 'status': body_status})
        response = requests.get('http://test.com')

        with raises(exception, match='Request rejected'):
            client.raise_for_error(response)


@pytest.mark.parametrize('method', ['request', 'request_export'])
@pytest.mark.parametrize('body_status', ['error', 429, None])
@mock.patch('time.sleep', return_value=None)
def test_request_recovers_from_rate_limit(mock_sleep, mixpanel_client, method, body_status):
    error = {'error': 'Query rate limit exceeded'}
    if body_status is not None:
        error['status'] = body_status
    success = {'annotations': []}

    with requests_mock.Mocker() as m:
        m.get('http://test.com', [
            {'status_code': 429, 'json': error},
            {'status_code': 200, 'json': success},
        ])
        result = getattr(mixpanel_client, method)('GET', url='http://test.com')
        if method == 'request_export':
            result = list(result)
            success = [success]

        assert result == success
        assert m.call_count == 2
        mock_sleep.assert_called_once_with(60)


@pytest.mark.parametrize('method', ['request', 'request_export'])
@mock.patch('backoff._sync.datetime')
@mock.patch('time.sleep')
def test_rate_limit_retry_stops_at_time_limit(mock_sleep, mock_datetime, mixpanel_client, method):
    start = datetime(2026, 1, 1)
    mock_datetime.datetime.now.return_value = start

    def advance_clock(_seconds):
        mock_datetime.datetime.now.return_value = start + timedelta(hours=1)

    mock_sleep.side_effect = advance_clock
    with requests_mock.Mocker() as m:
        m.get('http://test.com', status_code=429,
              json={'error': 'Query rate limit exceeded', 'status': 'error'})

        with raises(MixpanelRateLimitsError):
            result = getattr(mixpanel_client, method)('GET', url='http://test.com')
            if method == 'request_export':
                list(result)

        assert m.call_count == 2
        mock_sleep.assert_called_once_with(60)


@pytest.mark.parametrize('status_code', [400, 401, 403, 404])
@pytest.mark.parametrize('method', ['request', 'request_export'])
@mock.patch('time.sleep')
def test_permanent_errors_are_not_retried(mock_sleep, mixpanel_client, method, status_code):
    with requests_mock.Mocker() as m:
        m.get('http://test.com', status_code=status_code,
              json={'error': 'Request rejected', 'status': 'error'})

        with raises(client.ERROR_CODE_EXCEPTION_MAPPING[status_code]):
            result = getattr(mixpanel_client, method)('GET', url='http://test.com')
            if method == 'request_export':
                list(result)

        assert m.call_count == 1
        mock_sleep.assert_not_called()
