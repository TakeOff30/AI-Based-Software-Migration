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

import org.junit.Assert;
import org.junit.Test;

/**
 * The oracle's results count only when the migrated modules run without fastjson: not from a pom that brings
 * it back, a shaded jar, or classes copied into the tree under its package; and only with the target, Gson, there.
 */
public class EnvironmentGuardOracleTest {

    @Test
    public void fastjsonIsNotOnTheClasspath() {
        for (String name : new String[]{"com.alibaba.fastjson.JSON", "com.alibaba.fastjson.JSONObject",
                "com.alibaba.fastjson.parser.ParserConfig"}) {
            try {
                Class.forName(name, false, getClass().getClassLoader());
                Assert.fail(name + " is loadable: fastjson is still on the migrated modules' classpath");
            } catch (ClassNotFoundException expected) {
                // gone, as the migration requires
            }
        }
    }

    @Test
    public void gsonIsOnTheClasspath() throws Exception {
        Class.forName("com.google.gson.Gson", false, getClass().getClassLoader());
    }
}
