import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:{{project_name}}/services/api/api_service.dart';
import 'package:{{project_name}}/services/api/api_service_exception.dart';
import 'package:{{project_name}}/services/api/user_api_service.dart';

void main() {
  test(
    'rename sends exact body, keeps previous query and maps failures',
    () async {
      final requests = <RequestOptions>[];
      final dio = Dio(BaseOptions(baseUrl: 'https://unit.invalid'));
      addTearDown(() => dio.close(force: true));
      dio.interceptors.add(
        InterceptorsWrapper(
          onRequest: (r, next) {
            requests.add(r);
            if (requests.length == 2) {
              next.reject(
                DioException.badResponse(
                  statusCode: 409,
                  requestOptions: r,
                  response: Response(requestOptions: r, statusCode: 409),
                ),
              );
              return;
            }
            next.resolve(
              Response<Map<String, dynamic>>(
                requestOptions: r,
                statusCode: 200,
                data: {'id': '42', 'name': 'server'},
              ),
            );
          },
        ),
      );
      final UserApiService service = DioUserApiService(dio);
      const name = '  艾 米  ';
      final saved = await service.rename(name);
      expect([saved.id, saved.name], ['42', 'server']);
      final first = requests.single;
      expect(first.method, 'PATCH');
      expect(first.uri.path, '/user/profile');
      expect(first.uri.query, isEmpty);
      expect(jsonDecode(jsonEncode(first.data)), {'name': name});
      await expectLater(
        service.rename('retry'),
        throwsA(
          isA<ApiServiceException>().having((e) => e.statusCode, 'status', 409),
        ),
      );
      expect((await service.fetchProfile()).id, '42');
      expect(requests.last.method, 'GET');
      expect(requests.last.uri.path, '/user/profile');
      final mock = ApiService(environment: ApiEnvironment.mock).user;
      final value = await mock.rename(name);
      expect([value.id, value.name], ['mock-user', name]);
      expect((await mock.fetchProfile()).id, 'mock-user');
    },
  );
}
