package com.tripplanner.domain;

import static org.junit.jupiter.api.Assertions.*;

import com.sun.net.httpserver.HttpServer;
import com.tripplanner.agent.AgentClient;
import com.tripplanner.api.CapabilitiesController;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.*;
import tools.jackson.databind.json.JsonMapper;

class AmapGatewayTest {
  @Test
  void failedPhotoIsNotCachedButSuccessfulBytesAreReusedWithoutAnotherProviderReservation() throws Exception {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var transport = org.mockito.Mockito.mock(java.net.http.HttpClient.class);
    var budget = org.mockito.Mockito.mock(ExecutionGovernanceService.class);
    @SuppressWarnings("unchecked")
    var response = (java.net.http.HttpResponse<java.io.InputStream>) org.mockito.Mockito.mock(java.net.http.HttpResponse.class);
    org.mockito.Mockito.when(response.statusCode()).thenReturn(503, 200);
    byte[] bytes = {1, 2, 3};
    org.mockito.Mockito.when(response.body()).thenReturn(new java.io.ByteArrayInputStream(bytes), new java.io.ByteArrayInputStream(bytes));
    org.mockito.Mockito.when(response.headers()).thenReturn(java.net.http.HttpHeaders.of(
        java.util.Map.of("Content-Type", java.util.List.of("image/png")), (name, value) -> true));
    org.mockito.Mockito.when(transport.send(org.mockito.Mockito.any(java.net.http.HttpRequest.class),
        org.mockito.ArgumentMatchers.<java.net.http.HttpResponse.BodyHandler<java.io.InputStream>>any())).thenReturn(response);
    org.springframework.test.util.ReflectionTestUtils.setField(gateway, "http", transport);
    org.springframework.test.util.ReflectionTestUtils.setField(gateway, "governance", budget);
    var poi = JsonMapper.builder().build().createObjectNode();
    poi.putArray("photos").add("https://photos.amap.com.example.test/image.png")
        .add("http://photos.amap.com/photo.png");
    assertTrue(gateway.imageFromPoi("景点", poi).placeholder());
    assertArrayEquals(bytes, gateway.imageFromPoi("景点", poi).body());
    assertArrayEquals(bytes, gateway.imageFromPoi("景点", poi).body());
    var requests = org.mockito.ArgumentCaptor.forClass(java.net.http.HttpRequest.class);
    org.mockito.Mockito.verify(transport, org.mockito.Mockito.times(2)).send(requests.capture(),
        org.mockito.ArgumentMatchers.<java.net.http.HttpResponse.BodyHandler<java.io.InputStream>>any());
    for (var request : requests.getAllValues()) {
      assertEquals("https://photos.amap.com/photo.png", request.uri().toString());
    }
    org.mockito.Mockito.verify(budget, org.mockito.Mockito.times(2)).reserveAmap();
  }
  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({"503,image/png", "200,text/plain"})
  void rejectedPhotoResponseClosesItsInputStream(int status, String media) throws Exception {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var input = org.mockito.Mockito.spy(new java.io.ByteArrayInputStream(new byte[] {1}));
    var transport = org.mockito.Mockito.mock(java.net.http.HttpClient.class);
    @SuppressWarnings("unchecked")
    var response = (java.net.http.HttpResponse<java.io.InputStream>) org.mockito.Mockito.mock(java.net.http.HttpResponse.class);
    org.mockito.Mockito.when(response.statusCode()).thenReturn(status);
    org.mockito.Mockito.when(response.body()).thenReturn(input);
    org.mockito.Mockito.when(response.headers()).thenReturn(java.net.http.HttpHeaders.of(
        java.util.Map.of("Content-Type", java.util.List.of(media)), (name, value) -> true));
    org.mockito.Mockito.when(transport.send(org.mockito.Mockito.any(java.net.http.HttpRequest.class),
        org.mockito.ArgumentMatchers.<java.net.http.HttpResponse.BodyHandler<java.io.InputStream>>any())).thenReturn(response);
    org.springframework.test.util.ReflectionTestUtils.setField(gateway, "http", transport);
    var poi = JsonMapper.builder().build().createObjectNode();
    poi.putArray("photos").add("https://photos.amap.com/photo.png");
    assertTrue(gateway.imageFromPoi("景点", poi).placeholder());
    org.mockito.Mockito.verify(input).close();
  }

  @Test
  void exhaustedDurableBudgetPreventsPhotoNetworkRequest() {
    var gateway=new AmapGateway("http://127.0.0.1:"+server.getAddress().getPort(),"fixture",
        0,0,0,10,"test","no",JsonMapper.builder().build());
    var budget=org.mockito.Mockito.mock(ExecutionGovernanceService.class);
    org.mockito.Mockito.doThrow(new com.tripplanner.api.ApiException(429,"budget","OUTBOUND_BUDGET_EXHAUSTED"))
        .when(budget).reserveAmap();
    var transport=org.mockito.Mockito.mock(java.net.http.HttpClient.class);
    org.springframework.test.util.ReflectionTestUtils.setField(gateway,"governance",budget);
    org.springframework.test.util.ReflectionTestUtils.setField(gateway,"http",transport);
    var poi=JsonMapper.builder().build().createObjectNode();poi.putArray("photos").add("https://photos.amap.com/photo.png");
    assertTrue(gateway.imageFromPoi("景点",poi).placeholder());
    org.mockito.Mockito.verify(budget).reserveAmap();
    org.mockito.Mockito.verifyNoInteractions(transport);
    assertEquals(0,calls.get());
  }
  private HttpServer server;
  private final AtomicInteger calls = new AtomicInteger();

  @BeforeEach
  void start() throws Exception {
    server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
    server.createContext("/v3/place/text", exchange -> respond(exchange,
        exchange.getRequestURI().getRawQuery().contains("keywords=limit")
            ? "{\"status\":\"0\",\"info\":\"DAILY_QUERY_OVER_LIMIT\"}"
            : "{\"status\":\"1\",\"pois\":[{\"id\":\"fixture-1\",\"name\":\"可信名称\",\"cityname\":\"北京\",\"address\":\"可信地址\",\"location\":\"116.4,39.9\",\"photos\":[]}]}"));
    server.createContext("/v3/direction/walking", exchange -> respond(exchange,
        exchange.getRequestURI().getRawQuery().contains("120.0%2C39.9")
            ? "{\"status\":\"1\",\"route\":{\"paths\":[]}}"
            : "{\"status\":\"1\",\"route\":{\"paths\":[{\"distance\":\"600\",\"duration\":\"600\"}]}}"));
    server.createContext("/v3/direction/transit/integrated", exchange -> respond(exchange,
        "{\"status\":\"1\",\"route\":{\"transits\":[]}}"));
    server.createContext("/v3/geocode/geo", exchange -> respond(exchange,
        "{\"status\":\"1\",\"geocodes\":[{\"adcode\":\"110000\"}]}"));
    server.start();
  }

  @AfterEach
  void stop() { server.stop(0); }

  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.ValueSource(strings = {
      "116.41,39.91;116.42,39.9", "", "bad", "116.41,39.91;181,39", "116.41,39.91;NaN,39",
      "116.41,39.91;116.42,-91", "116.41,39.91;116.42,39.9;", "116.40,39.9;116.42,39.9",
      "116.410004,39.910005", "116.410004,39.910005;116.410004,39.910005",
      "116.41,39.91;116.41,39.91", "116.410004,39.910005;116.42,39.9", "116.41,39.91001;116.42,39.9"})
  void walkGeometryRequiresAllStepsAndStaysOutOfPlanningFacts(String next) {
    var json = JsonMapper.builder().build();
    server.removeContext("/v3/direction/walking");
    server.createContext("/v3/direction/walking", exchange -> respond(exchange,
        """
        {"status":"1","route":{"paths":[{"distance":"3400","duration":"2400",
          "steps":[{"polyline":"116.4,39.9;116.41,39.91"},{"polyline":"%s"}]}]}}
        """.formatted(next)));
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        60, 60, 60, 10, "test", "no", json);
    var body = json.createObjectNode().put("city", "北京").put("destination_city", "北京");
    var left = body.putObject("origin").put("longitude", 116.4).put("latitude", 39.9);
    var right = body.putObject("destination").put("longitude", 116.42).put("latitude", 39.9);
    assertFalse(gateway.routeBetween(left, right, "walking", "北京").has("polyline"));
    var route = gateway.route(body);
    assertEquals(3400, route.path("distance").asInt());
    assertEquals(1, calls.get());
    if (next.equals("116.41,39.91;116.42,39.9")) {
      assertEquals(json.readTree("[[116.4,39.9],[116.41,39.91],[116.42,39.9]]"), route.get("polyline"));
      route.remove("polyline");
      assertEquals(3, gateway.route(body).path("polyline").size());
    } else if (next.equals("116.410004,39.910005;116.42,39.9")) {
      assertEquals(json.readTree("[[116.4,39.9],[116.41,39.91],[116.410004,39.910005],[116.42,39.9]]"),
          route.get("polyline"));
    } else assertFalse(route.has("polyline"));
  }

  @Test
  void boundedSearchCacheAndDirectLocationRoutingWork() {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        60, 60, 60, 10, "test", "no", JsonMapper.builder().build());
    assertEquals("可信名称", gateway.search("景点", "北京", true).get(0).path("name").asText());
    assertEquals("可信名称", gateway.search("景点", "北京", true).get(0).path("name").asText());
    assertEquals(1, calls.get(), "相同搜索应命中有界缓存");
    var left = JsonMapper.builder().build().createObjectNode().put("longitude", 116.4).put("latitude", 39.9);
    var right = JsonMapper.builder().build().createObjectNode().put("longitude", 116.5).put("latitude", 39.9);
    var route = gateway.routeBetween(left, right, "walking", "北京");
    assertEquals(600, route.path("duration").asInt());
    assertEquals(600, route.path("distance").asInt());
    gateway.routeBetween(left, right, "walking", "北京");
    assertEquals(2, calls.get(), "相同路线应复用短时缓存，不重复请求地图服务");
  }

  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({"-1,30,0", "NaN,30,0", "Infinity,30,0", "100,0,0",
      "100,-1,0", "100,30,bad", "100,30,-1", "100,30,NaN", "100,30,Infinity"})
  void invalidRouteIsNotCached(String distance, String duration, String walking) {
    var json = JsonMapper.builder().build();
    var invalid = json.createObjectNode().put("distance", distance).put("duration", duration).put("walking_distance", walking);
    var valid = json.createObjectNode().put("distance", 100).put("duration", 30).put("walking_distance", 0);
    server.createContext("/v3/direction/driving", exchange -> {
      var body = json.createObjectNode().put("status", "1");
      body.putObject("route").putArray("paths").add(calls.get() == 0 ? invalid : valid);
      respond(exchange, body.toString());
    });
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", json);
    var left = json.createObjectNode().put("longitude", 116.4).put("latitude", 39.9);
    var right = json.createObjectNode().put("longitude", 116.401).put("latitude", 39.9);
    var error = assertThrows(com.tripplanner.api.ApiException.class,
        () -> gateway.routeBetween(left, right, "driving", "北京"));
    assertEquals(503, error.status);
    assertEquals("ROUTE_UNVERIFIED", error.code);
    var recovered = gateway.routeBetween(left, right, "driving", "北京");
    assertEquals(30, recovered.path("duration").asInt());
    assertTrue(recovered.path("description").asText().contains("不足1分钟"));
    assertEquals(2, calls.get());
  }

  @Test
  void rateLimitAndMissingRouteHaveExplicitErrors() {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var limited = assertThrows(com.tripplanner.api.ApiException.class,
        () -> gateway.search("limit", "北京", true));
    assertEquals(429, limited.status); assertEquals("MAP_RATE_LIMITED", limited.code);
    var left = JsonMapper.builder().build().createObjectNode().put("longitude", 120.0).put("latitude", 39.9);
    var right = JsonMapper.builder().build().createObjectNode().put("longitude", 120.1).put("latitude", 39.9);
    var missing = assertThrows(com.tripplanner.api.ApiException.class,
        () -> gateway.routeBetween(left, right, "walking", "北京"));
    assertEquals(503, missing.status); assertEquals("ROUTE_UNVERIFIED", missing.code);
  }

  @org.junit.jupiter.params.ParameterizedTest
  @org.junit.jupiter.params.provider.CsvSource({
      "USER_OUTBOUND_QUOTA,429,429,USER_OUTBOUND_QUOTA",
      "CAMPAIGN_ID_MISMATCH,409,409,CAMPAIGN_ID_MISMATCH",
      "CAMPAIGN_ID_MISMATCH,429,503,ROUTE_UNVERIFIED",
      "MAP_RATE_LIMITED,429,503,ROUTE_UNVERIFIED"})
  void shortWalkPreservesReservationRejectionAndOriginalTransitFailure(
      String code, int rejection, int status, String expected) {
    var json = JsonMapper.builder().build();
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", json);
    var budget = org.mockito.Mockito.mock(ExecutionGovernanceService.class);
    org.mockito.Mockito.doNothing().doThrow(new com.tripplanner.api.ApiException(rejection, "limited", code))
        .when(budget).reserveAmap();
    org.springframework.test.util.ReflectionTestUtils.setField(gateway, "governance", budget);
    var left = json.createObjectNode().put("longitude", 116.4).put("latitude", 39.9);
    var right = json.createObjectNode().put("longitude", 116.5).put("latitude", 39.9);
    var error = assertThrows(com.tripplanner.api.ApiException.class,
        () -> gateway.routeBetween(left, right, "transit", "北京"));
    assertEquals(status, error.status);
    assertEquals(expected, error.code);
    assertEquals(1, calls.get());
  }

  @Test
  void nearbyTransitWithoutAnItineraryUsesVerifiedWalkingRoute() {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var left = JsonMapper.builder().build().createObjectNode().put("longitude", 116.4).put("latitude", 39.9);
    var right = JsonMapper.builder().build().createObjectNode().put("longitude", 116.5).put("latitude", 39.9);
    var route = gateway.routeBetween(left, right, "transit", "北京");
    assertEquals("walking", route.path("route_type").asText());
    assertEquals("transit", route.path("fallback_from").asText());
    assertEquals(600, route.path("distance").asInt());
  }

  @Test
  void missingPoiIdReturnsEscapedPlaceholderWithoutSearchingByName() {
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var agent = org.mockito.Mockito.mock(AgentClient.class);
    var response = new CapabilitiesController(agent, gateway).photoImage("<无图&景点>", "", "北京");
    assertEquals("placeholder", response.getHeaders().getFirst("X-Trip-Image-Source"));
    assertEquals("image/svg+xml", response.getHeaders().getFirst("Content-Type"));
    assertTrue(new String(response.getBody(), StandardCharsets.UTF_8).contains("&lt;无图&amp;景点&gt;"));
    org.mockito.Mockito.verifyNoInteractions(agent);
    assertEquals(0, calls.get());
  }

  @Test
  void missingTemperatureIsUnknownAndRealZeroIsPreserved() {
    server.createContext("/v3/weather/weatherInfo", exchange -> respond(exchange,
        "{\"status\":\"1\",\"forecasts\":[{\"casts\":[{\"date\":\"2026-10-30\",\"nighttemp\":\"0\"}]}]}"));
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var weather = gateway.weather("北京").get(0);
    assertTrue(weather.path("day_temp").isNull());
    assertEquals(0, weather.path("night_temp").asInt());
  }

  @Test
  void malformedTemperatureHasExplicitUpstreamError() {
    server.createContext("/v3/weather/weatherInfo", exchange -> respond(exchange,
        "{\"status\":\"1\",\"forecasts\":[{\"casts\":[{\"date\":\"2026-10-30\",\"daytemp\":\"invalid\"}]}]}"));
    var gateway = new AmapGateway("http://127.0.0.1:" + server.getAddress().getPort(), "fixture",
        0, 0, 0, 10, "test", "no", JsonMapper.builder().build());
    var error = assertThrows(com.tripplanner.api.ApiException.class, () -> gateway.weather("北京"));
    assertEquals(503, error.status);
    assertEquals("WEATHER_UNVERIFIED", error.code);
  }

  private void respond(com.sun.net.httpserver.HttpExchange exchange, String body) throws java.io.IOException {
    calls.incrementAndGet();
    byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
    exchange.getResponseHeaders().set("Content-Type", "application/json");
    exchange.sendResponseHeaders(200, bytes.length);
    exchange.getResponseBody().write(bytes);
    exchange.close();
  }
}
