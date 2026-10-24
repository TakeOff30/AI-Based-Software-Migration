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

import ch.qos.logback.classic.Level;
import com.baomidou.mybatisplus.core.metadata.IPage;
import com.baomidou.mybatisplus.extension.plugins.pagination.Page;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.apache.dolphinscheduler.api.enums.Status;
import org.apache.dolphinscheduler.api.service.DataSourceService;
import org.apache.dolphinscheduler.api.utils.PageInfo;
import org.apache.dolphinscheduler.common.Constants;
import org.apache.dolphinscheduler.common.enums.DbConnectType;
import org.apache.dolphinscheduler.common.enums.DbType;
import org.apache.dolphinscheduler.common.enums.UserType;
import org.apache.dolphinscheduler.dao.entity.DataSource;
import org.apache.dolphinscheduler.dao.entity.User;
import org.apache.dolphinscheduler.dao.mapper.DataSourceMapper;
import org.apache.dolphinscheduler.dao.mapper.DataSourceUserMapper;
import org.junit.AfterClass;
import org.junit.Assert;
import org.junit.Before;
import org.junit.BeforeClass;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.mockito.ArgumentCaptor;
import org.mockito.InjectMocks;
import org.mockito.Mock;
import org.mockito.Mockito;
import org.mockito.junit.MockitoJUnitRunner;
import org.slf4j.LoggerFactory;

import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.Driver;
import java.sql.DriverManager;
import java.sql.DriverPropertyInfo;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.logging.Logger;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;

/**
 * How data source parameters are built, stored, masked and turned into a JDBC connection.
 * A recording JDBC driver stands in for every database, so the connection a parameter
 * string produces is observable without one.
 */
@RunWith(MockitoJUnitRunner.Silent.class)
public class DataSourceServiceOracleTest {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final RecordingDriver DRIVER = new RecordingDriver();

    @InjectMocks
    private DataSourceService dataSourceService;

    @Mock
    private DataSourceMapper dataSourceMapper;

    @Mock
    private DataSourceUserMapper datasourceUserMapper;

    private static final List<Driver> REAL_DRIVERS = new ArrayList<>();

    /** Real drivers would try the network first; only the recording driver answers while this class runs. */
    @BeforeClass
    public static void registerDriver() throws SQLException {
        REAL_DRIVERS.addAll(Collections.list(DriverManager.getDrivers()));
        for (Driver driver : REAL_DRIVERS) {
            DriverManager.deregisterDriver(driver);
        }
        DriverManager.registerDriver(DRIVER);
    }

    @AfterClass
    public static void deregisterDriver() throws SQLException {
        DriverManager.deregisterDriver(DRIVER);
        for (Driver driver : REAL_DRIVERS) {
            DriverManager.registerDriver(driver);
        }
    }

    @Before
    public void resetDriver() {
        DRIVER.url = null;
        DRIVER.user = null;
        DRIVER.password = null;
    }

    private static JsonNode tree(Object json) throws Exception {
        return MAPPER.readTree(String.valueOf(json));
    }

    private static User admin() {
        User user = new User();
        user.setId(1);
        user.setUserName("admin");
        user.setUserType(UserType.ADMIN_USER);
        return user;
    }

    private String mysqlParameter(String password, String other) {
        return dataSourceService.buildParameter("ds", "desc", DbType.MYSQL, "127.0.0.1", "3306", "test",
                null, "root", password, null, other);
    }

    @Test
    public void buildParameterWritesConnectionFieldsAndOtherOptions() throws Exception {
        JsonNode json = tree(mysqlParameter("secret", "{\"useSSL\":\"false\",\"characterEncoding\":\"utf8\"}"));
        Assert.assertEquals("jdbc:mysql://127.0.0.1:3306", json.get(Constants.ADDRESS).asText());
        Assert.assertEquals("test", json.get(Constants.DATABASE).asText());
        Assert.assertEquals("jdbc:mysql://127.0.0.1:3306/test", json.get(Constants.JDBC_URL).asText());
        Assert.assertEquals("root", json.get(Constants.USER).asText());
        Assert.assertEquals("secret", json.get(Constants.PASSWORD).asText());
        Assert.assertEquals("useSSL=false&characterEncoding=utf8", json.get(Constants.OTHER).asText());
    }

    @Test
    public void buildParameterUsesTheSeparatorOfEachDatabase() throws Exception {
        String hive = dataSourceService.buildParameter("h", "", DbType.HIVE, "127.0.0.1", "10000", "default",
                null, "hive", "pw", null, "{\"a\":\"1\",\"b\":\"2\"}");
        Assert.assertEquals("a=1;b=2", tree(hive).get(Constants.OTHER).asText());

        String db2 = dataSourceService.buildParameter("d", "", DbType.DB2, "127.0.0.1", "50000", "sample",
                null, "db2", "pw", null, "{\"a\":\"1\"}");
        Assert.assertEquals("a=1;", tree(db2).get(Constants.OTHER).asText());

        String oracleSid = dataSourceService.buildParameter("o", "", DbType.ORACLE, "127.0.0.1", "1521", "orcl",
                null, "scott", "tiger", DbConnectType.ORACLE_SID, "");
        JsonNode oracle = tree(oracleSid);
        Assert.assertEquals("jdbc:oracle:thin:@127.0.0.1:1521:orcl", oracle.get(Constants.JDBC_URL).asText());
        Assert.assertFalse(oracle.has(Constants.OTHER));
    }

    @Test
    public void buildParameterGivesTheSameResultWithDebugLogging() throws Exception {
        ch.qos.logback.classic.Logger logger =
                (ch.qos.logback.classic.Logger) LoggerFactory.getLogger(DataSourceService.class);
        Level before = logger.getLevel();
        logger.setLevel(Level.DEBUG);
        try {
            JsonNode json = tree(mysqlParameter("secret", "{\"useSSL\":\"false\"}"));
            Assert.assertEquals("useSSL=false", json.get(Constants.OTHER).asText());
            Assert.assertEquals("secret", json.get(Constants.PASSWORD).asText());
        } finally {
            logger.setLevel(before);
        }
    }

    @Test
    public void checkConnectionOpensTheJdbcUrlWithTheStoredCredentials() {
        String parameter = dataSourceService.buildParameter("pg", "", DbType.POSTGRESQL, "127.0.0.1", "5432", "db",
                null, "pguser", "pgpass", null, "{\"ssl\":\"false\"}");
        Assert.assertTrue(dataSourceService.checkConnection(DbType.POSTGRESQL, parameter));
        Assert.assertEquals("jdbc:postgresql://127.0.0.1:5432/db?ssl=false", DRIVER.url);
        Assert.assertEquals("pguser", DRIVER.user);
        Assert.assertEquals("pgpass", DRIVER.password);
    }

    /**
     * Every database type parses its parameter into its own data source class. When the type's JDBC driver
     * is on the classpath the recording driver receives the connection; when it is not, the check fails.
     */
    @Test
    public void checkConnectionParsesTheParameterOfEveryDatabaseType() {
        Object[][] cases = {
                {DbType.MYSQL, "com.mysql.jdbc.Driver", "3306", "jdbc:mysql://127.0.0.1:3306/db"},
                {DbType.HIVE, "org.apache.hive.jdbc.HiveDriver", "10000", "jdbc:hive2://127.0.0.1:10000/db"},
                {DbType.SPARK, "org.apache.hive.jdbc.HiveDriver", "10000", "jdbc:hive2://127.0.0.1:10000/db"},
                {DbType.CLICKHOUSE, "ru.yandex.clickhouse.ClickHouseDriver", "8123", "jdbc:clickhouse://127.0.0.1:8123/db"},
                {DbType.ORACLE, "oracle.jdbc.driver.OracleDriver", "1521", "jdbc:oracle:thin:@//127.0.0.1:1521/db"},
                {DbType.SQLSERVER, "com.microsoft.sqlserver.jdbc.SQLServerDriver", "1433", "jdbc:sqlserver://127.0.0.1:1433;databaseName=db"},
                {DbType.DB2, "com.ibm.db2.jcc.DB2Driver", "50000", "jdbc:db2://127.0.0.1:50000/db"},
        };
        for (Object[] c : cases) {
            DbType type = (DbType) c[0];
            resetDriver();
            String parameter = dataSourceService.buildParameter("x", "", type, "127.0.0.1", (String) c[2], "db",
                    null, "u-" + type, "p-" + type, DbConnectType.ORACLE_SERVICE_NAME, "");
            boolean connected = dataSourceService.checkConnection(type, parameter);
            if (driverPresent((String) c[1])) {
                Assert.assertTrue(type + " should connect", connected);
                Assert.assertEquals(type + " url", c[3], DRIVER.url);
                Assert.assertEquals("u-" + type, DRIVER.user);
                Assert.assertEquals("p-" + type, DRIVER.password);
            } else {
                Assert.assertFalse(type + " has no driver", connected);
            }
        }
    }

    @Test
    public void updateKeepsTheOldPasswordWhenNoneIsGiven() throws Exception {
        DataSource stored = new DataSource();
        stored.setId(7);
        stored.setUserId(1);
        stored.setName("pg");
        stored.setType(DbType.POSTGRESQL);
        stored.setConnectionParams(dataSourceService.buildParameter("pg", "", DbType.POSTGRESQL, "127.0.0.1", "5432",
                "db", null, "pguser", "old-secret", null, ""));
        Mockito.when(dataSourceMapper.selectById(7)).thenReturn(stored);

        String withoutPassword = dataSourceService.buildParameter("pg", "", DbType.POSTGRESQL, "127.0.0.1", "5432",
                "db2", null, "pguser", "", null, "");
        Map<String, Object> result = dataSourceService.updateDataSource(7, admin(), "pg", "new desc",
                DbType.POSTGRESQL, withoutPassword);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        Assert.assertEquals("old-secret", DRIVER.password);
        Assert.assertEquals("jdbc:postgresql://127.0.0.1:5432/db2", DRIVER.url);
        ArgumentCaptor<DataSource> saved = ArgumentCaptor.forClass(DataSource.class);
        Mockito.verify(dataSourceMapper).updateById(saved.capture());
        JsonNode params = tree(saved.getValue().getConnectionParams());
        Assert.assertEquals("old-secret", params.get(Constants.PASSWORD).asText());
        Assert.assertEquals("db2", params.get(Constants.DATABASE).asText());
        Assert.assertEquals("pguser", params.get(Constants.USER).asText());
    }

    @Test
    public void updateUsesTheNewPasswordWhenOneIsGiven() throws Exception {
        DataSource stored = new DataSource();
        stored.setId(8);
        stored.setUserId(1);
        stored.setName("pg");
        stored.setType(DbType.POSTGRESQL);
        stored.setConnectionParams(dataSourceService.buildParameter("pg", "", DbType.POSTGRESQL, "127.0.0.1", "5432",
                "db", null, "pguser", "old-secret", null, ""));
        Mockito.when(dataSourceMapper.selectById(8)).thenReturn(stored);

        String withPassword = dataSourceService.buildParameter("pg", "", DbType.POSTGRESQL, "127.0.0.1", "5432",
                "db", null, "pguser", "new-secret", null, "");
        Map<String, Object> result = dataSourceService.updateDataSource(8, admin(), "pg", "", DbType.POSTGRESQL,
                withPassword);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        Assert.assertEquals("new-secret", DRIVER.password);
        ArgumentCaptor<DataSource> saved = ArgumentCaptor.forClass(DataSource.class);
        Mockito.verify(dataSourceMapper).updateById(saved.capture());
        Assert.assertEquals("new-secret", tree(saved.getValue().getConnectionParams()).get(Constants.PASSWORD).asText());
    }

    @Test
    public void pagedListMasksEveryPasswordAndKeepsTheOtherFields() throws Exception {
        DataSource dataSource = new DataSource();
        dataSource.setId(3);
        dataSource.setName("mysql");
        dataSource.setType(DbType.MYSQL);
        dataSource.setConnectionParams(mysqlParameter("secret", "{\"useSSL\":\"false\"}"));
        Page<DataSource> page = new Page<>(1, 10);
        page.setRecords(Collections.singletonList(dataSource));
        page.setTotal(1);
        Mockito.when(dataSourceMapper.selectPaging(any(IPage.class), anyInt(), anyString())).thenReturn(page);

        Map<String, Object> result = dataSourceService.queryDataSourceListPaging(admin(), "", 1, 10);

        Assert.assertEquals(Status.SUCCESS, result.get(Constants.STATUS));
        @SuppressWarnings("unchecked")
        List<DataSource> listed = ((PageInfo<DataSource>) result.get(Constants.DATA_LIST)).getLists();
        JsonNode params = tree(listed.get(0).getConnectionParams());
        Assert.assertEquals(Constants.XXXXXX, params.get(Constants.PASSWORD).asText());
        Assert.assertEquals("root", params.get(Constants.USER).asText());
        Assert.assertEquals("jdbc:mysql://127.0.0.1:3306/test", params.get(Constants.JDBC_URL).asText());
        Assert.assertEquals("useSSL=false", params.get(Constants.OTHER).asText());
    }

    private static boolean driverPresent(String className) {
        try {
            Class.forName(className);
            return true;
        } catch (Throwable e) {
            return false;
        }
    }

    /** Accepts every JDBC URL and records what it was asked to open. */
    static final class RecordingDriver implements Driver {
        volatile String url;
        volatile String user;
        volatile String password;

        @Override
        public Connection connect(String url, Properties info) {
            if (url == null || !url.startsWith("jdbc:")) {
                return null;
            }
            this.url = url;
            this.user = info.getProperty("user");
            this.password = info.getProperty("password");
            return (Connection) Proxy.newProxyInstance(Connection.class.getClassLoader(), new Class[]{Connection.class},
                    (proxy, method, args) -> {
                        Class<?> returnType = method.getReturnType();
                        if (returnType == boolean.class) {
                            return false;
                        }
                        if (returnType == int.class) {
                            return 0;
                        }
                        return null;
                    });
        }

        @Override
        public boolean acceptsURL(String url) {
            return url != null && url.startsWith("jdbc:");
        }

        @Override
        public DriverPropertyInfo[] getPropertyInfo(String url, Properties info) {
            return new DriverPropertyInfo[0];
        }

        @Override
        public int getMajorVersion() {
            return 1;
        }

        @Override
        public int getMinorVersion() {
            return 0;
        }

        @Override
        public boolean jdbcCompliant() {
            return false;
        }

        @Override
        public Logger getParentLogger() {
            return Logger.getGlobal();
        }
    }
}
