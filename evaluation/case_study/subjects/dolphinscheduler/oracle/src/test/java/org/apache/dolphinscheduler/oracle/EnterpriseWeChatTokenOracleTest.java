/*
 * Licensed to the Apache Software Foundation (ASF) under one or more
 * contributor license agreements.  See the NOTICE file distributed with
 * this work for additional information regarding copyright ownership.
 * The ASF licenses this file to You under the Apache License, Version 2.0
 * (the "License"); you may not use this file except in compliance with
 * the License.  You may obtain a copy of the License at
 *
 *    http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */
package org.apache.dolphinscheduler.oracle;

import com.sun.net.httpserver.HttpServer;
import org.apache.dolphinscheduler.alert.utils.EnterpriseWeChatUtils;
import org.junit.Assert;
import org.junit.Test;

import java.io.OutputStream;
import java.lang.reflect.Field;
import java.lang.reflect.Modifier;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;

/**
 * The Enterprise WeChat access token is read from the token endpoint's JSON answer. A local HTTP
 * server on 127.0.0.1 plays the endpoint, so the real HTTP client runs and nothing leaves the host.
 */
public class EnterpriseWeChatTokenOracleTest {

    private static final String TOKEN_URL_FIELD = "ENTERPRISE_WE_CHAT_TOKEN_URL_REPLACE";

    @Test
    public void tokenIsTheAccessTokenField() throws Exception {
        byte[] answer = "{\"errcode\":0,\"errmsg\":\"ok\",\"access_token\":\"tok-123\",\"expires_in\":7200}"
                .getBytes(StandardCharsets.UTF_8);
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/cgi-bin/gettoken", exchange -> {
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, answer.length);
            try (OutputStream body = exchange.getResponseBody()) {
                body.write(answer);
            }
        });
        server.start();
        // The token URL is commented out in the default alert.properties, so the constant is replaced here.
        Field field = EnterpriseWeChatUtils.class.getDeclaredField(TOKEN_URL_FIELD);
        field.setAccessible(true);
        Field modifiers = Field.class.getDeclaredField("modifiers");
        modifiers.setAccessible(true);
        modifiers.setInt(field, field.getModifiers() & ~Modifier.FINAL);
        Object original = field.get(null);
        field.set(null, "http://127.0.0.1:" + server.getAddress().getPort() + "/cgi-bin/gettoken?corpid=c&corpsecret=s");
        try {
            Assert.assertEquals("tok-123", EnterpriseWeChatUtils.getToken());
        } finally {
            field.set(null, original);
            server.stop(0);
        }
    }
}
