import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/services/api/api_service.dart';
import 'package:{{project_name}}/services/api/api_service_exception.dart';
import 'package:{{project_name}}/services/api/user_api_service.dart';

void main() {
  test(
    'query omission, nested result, mock, malformed payload and 401',
    () async {
      final requests = <RequestOptions>[];
      final dio = Dio(BaseOptions(baseUrl: 'https://unit.invalid'));
      addTearDown(() => dio.close(force: true));
      dio.interceptors.add(
        InterceptorsWrapper(
          onRequest: (r, next) {
            requests.add(r);
            if (requests.length == 4) {
              next.reject(
                DioException.badResponse(
                  statusCode: 401,
                  requestOptions: r,
                  response: Response(requestOptions: r, statusCode: 401),
                ),
              );
              return;
            }
            next.resolve(
              Response<Map<String, dynamic>>(
                requestOptions: r,
                statusCode: 200,
                data: {
                  'id': 'wrong',
                  'name': 'wrong',
                  if (requests.length != 3)
                    'payload': {'id': 'u2', 'name': 'Ada'},
                },
              ),
            );
          },
        ),
      );
      final UserApiService service = DioUserApiService(dio);
      expect((await service.fetchProfile(locale: 'zh-Hant')).name, 'Ada');
      expect((await service.fetchProfile()).id, 'u2');
      expect(requests.first.queryParameters, {'locale': 'zh-Hant'});
      expect(requests.last.uri.queryParameters, isEmpty);
      await expectLater(
        service.fetchProfile(),
        throwsA(isNot(isA<ApiServiceException>())),
      );
      await expectLater(
        service.fetchProfile(),
        throwsA(
          isA<ApiServiceException>()
              .having((e) => e.statusCode, 'status', 401)
              .having((e) => e.path, 'path', '/v2/me'),
        ),
      );
      expect(requests, hasLength(4));
      for (final r in requests) {
        expect(r.method, 'GET');
        expect(r.uri.path, '/v2/me');
      }
      final mock = await ApiService(environment: ApiEnvironment.mock).user
          .fetchProfile(locale: 'ko');
      expect([mock.id, mock.name], ['mock-user', 'Mock User']);
    },
  );
}
