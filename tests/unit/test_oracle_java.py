"""Oracle preservation for JUnit test files: harness edits pass, oracle edits are rejected."""

from __future__ import annotations

import pytest

from graph.oracle import checker_for

BEFORE = """
import javax.persistence.EntityManager;
import javax.persistence.EntityNotFoundException;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class ItemRepositoryTest {
    @Test
    void findsItem() {
        EntityManager em = javax.persistence.Persistence.createEntityManagerFactory("pu").createEntityManager();
        Item item = new ItemRepository(em).find(1L);
        assertEquals("pen", item.getName());
        assertTrue(item.getPrice() > 2);
    }

    @Test
    void missingItemThrows() {
        assertThrows(EntityNotFoundException.class, () -> repo(1L).find(99L));
    }
}
"""

PRICE_ASSERT = "        assertTrue(item.getPrice() > 2);\n"

SWAP_BEFORE = """
class DependentParamTest {
    @Test void addsSpecialParam() {
        String full = "{\\"type\\":\\"DEPENDENT\\",\\"dependence\\":{}}";
        JSONObject taskNode = JSONUtils.parseObject(full);
        if (taskNode.getString("type") != null) {
            JSONObject dependent = factory.get(taskNode.getString("type")).addImportSpecialParam(taskNode);
            JSONAssert.assertEquals(taskNode.toString(), dependent.toString(), false);
        }
        String empty = "{\\"type\\":\\"DEPENDENT\\"}";
        JSONObject taskNodeEmpty = JSONUtils.parseObject(empty);
        if (taskNodeEmpty.getString("type") != null) {
            JSONObject dependent = factory.get(taskNodeEmpty.getString("type")).addImportSpecialParam(taskNode);
            JSONAssert.assertEquals(taskNodeEmpty.toString(), dependent.toString(), false);
        }
    }
}
"""

PARSE_TO_OBJECT = """
class T {
    @Test void parses() {
        String json = "{\\"a\\":1}";
        JSONObject parsed = JSON.parseObject(json);
        Item item = parsed.toJavaObject(Item.class);
        assertEquals(1, item.getA());
    }
}
"""

SERIALIZES = """
class T {
    @Test void serializes() {
        String out = JSON.toJSONString(fullUser);
        assertEquals(expectedJson, out);
    }
}
"""

JPA = (("javax.persistence",), ("jakarta.persistence",))
FASTJSON_TO_GSON = (("com.alibaba.fastjson",), ("com.google.gson",))


def _reasons(before: str, after: str, libraries: tuple[tuple[str, ...], tuple[str, ...]] = JPA) -> list[str]:
    prefixes, replacements = libraries
    checker = checker_for("maven", library_prefixes=prefixes, replacement_prefixes=replacements)
    return [v.reason for v in checker.compare(before, after)]


@pytest.mark.parametrize(
    ("before", "after", "libraries"),
    [
        pytest.param(
            BEFORE,
            BEFORE.replace("javax.persistence", "jakarta.persistence").replace("item.getName()", "item.name()"),
            JPA,
            id="javax_to_jakarta_harness_migration",
        ),
        pytest.param(
            "class T {\n    @Test void bound() { assertEquals(Limits.MIN, lower()); }\n}\n",
            "class T {\n    @Test void bound() { assertEquals(-Limits.MAX, lower()); }\n}\n",
            JPA,
            id="library_constant_as_expression",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace(PRICE_ASSERT, "        try { assertTrue(item.getPrice() > 2); } finally { em.close(); }\n"),
            JPA,
            id="assert_moved_into_try_finally",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace(PRICE_ASSERT, "        try (var c = open()) { assertTrue(item.getPrice() > 2); }\n"),
            JPA,
            id="assert_moved_into_try_with_resources",
        ),
        pytest.param(
            SWAP_BEFORE,
            SWAP_BEFORE.replace("JSONObject ", "JsonObject ")
            .replace("JSONUtils.parseObject(full)", "JsonParser.parseString(full).getAsJsonObject()")
            .replace("JSONUtils.parseObject(empty)", "JsonParser.parseString(empty).getAsJsonObject()")
            .replace('.getString("type")', '.get("type").getAsString()'),
            FASTJSON_TO_GSON,
            id="api_substitution_in_calls_feeding_the_actual_side",
        ),
        pytest.param(
            PARSE_TO_OBJECT,
            PARSE_TO_OBJECT.replace(
                "        JSONObject parsed = JSON.parseObject(json);\n        Item item = parsed.toJavaObject(Item.class);",
                '        Gson gson = new GsonBuilder().setDateFormat("yyyy-MM-dd").create();\n'
                "        Item item = gson.fromJson(json, Item.class);",
            ),
            FASTJSON_TO_GSON,
            id="inlined_local_and_added_target_object",
        ),
    ],
)
def test_accepts_edits_that_keep_the_oracle(before, after, libraries):
    assert _reasons(before, after, libraries) == []


@pytest.mark.parametrize(
    ("before", "after", "expected", "libraries"),
    [
        pytest.param(
            BEFORE,
            BEFORE.replace("javax.persistence.EntityNotFoundException", "com.acme.testing.FakeNotFound").replace(
                "assertThrows(EntityNotFoundException.class", "assertThrows(FakeNotFound.class"
            ),
            ["assert_changed"],
            JPA,
            id="library_exception_to_type_outside_replacements",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace("assertThrows(EntityNotFoundException.class", "assertThrows(RuntimeException.class"),
            ["assert_changed"],
            JPA,
            id="library_exception_widened_to_java_lang",
        ),
        pytest.param(
            BEFORE, BEFORE.replace('"pen"', '"pencil"'), ["assert_changed"], JPA, id="changed_expected_literal",
        ),
        pytest.param(
            "class T {\n    @Test void total() {\n        int expected = 3;\n        assertEquals(expected, compute());\n    }\n}\n",
            "class T {\n    @Test void total() {\n        int expected = 4;\n        assertEquals(expected, compute());\n    }\n}\n",
            ["assert_changed"],
            JPA,
            id="changed_literal_through_local_variable",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace('assertEquals("pen", item.getName());', 'assertEquals("pen", "pen");'),
            ["assert_changed"],
            JPA,
            id="actual_side_replaced_by_literal",
        ),
        pytest.param(
            "class T {\n    @Test void offset() { assertEquals(5, offset()); }\n}\n",
            "class T {\n    @Test void offset() { assertEquals(-5, offset()); }\n}\n",
            ["assert_changed"],
            JPA,
            id="sign_change_of_expected_literal",
        ),
        pytest.param(BEFORE, BEFORE.replace(PRICE_ASSERT, ""), ["assert_removed"], JPA, id="removed_assert"),
        pytest.param(
            BEFORE,
            BEFORE.replace(PRICE_ASSERT, "        try { assertTrue(item.getPrice() > 2); } catch (AssertionError e) { }\n"),
            ["assert_changed"],
            JPA,
            id="assert_swallowed_by_try_catch",
        ),
        pytest.param(
            'class T {\n    @Test void body() {\n        assertThat(client.get("/a").body()).isEqualTo("ok").hasSize(2);\n    }\n}\n',
            'class T {\n    @Test void body() {\n        assertThat(client.get("/a").body()).isEqualTo("ok").hasSize(3);\n    }\n}\n',
            ["assert_changed"],
            JPA,
            id="changed_assertj_chain_value",
        ),
        pytest.param(
            "class T {\n    @Test void body() {\n        assertThat(response.status(), equalTo(200));\n    }\n}\n",
            "class T {\n    @Test void body() {\n        assertThat(response.status(), greaterThan(200));\n    }\n}\n",
            ["assert_changed"],
            JPA,
            id="changed_hamcrest_matcher",
        ),
        pytest.param(
            "import org.junit.Test;\npublic class T {\n    @Test(expected = IllegalStateException.class)\n"
            "    public void fails() { service.run(); }\n}\n",
            "import org.junit.Test;\npublic class T {\n    @Test(expected = Exception.class)\n"
            "    public void fails() { service.run(); }\n}\n",
            ["assert_changed"],
            JPA,
            id="changed_junit4_expected_exception",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace(
                "    @Test\n    void missingItemThrows() {\n"
                "        assertThrows(EntityNotFoundException.class, () -> repo(1L).find(99L));\n    }\n",
                "",
            ),
            ["test_removed"],
            JPA,
            id="removed_test",
        ),
        pytest.param(
            "public class LegacyTest extends junit.framework.TestCase {\n"
            "    public void testAdd() { assertEquals(2, 1 + 1); }\n}\n",
            "public class LegacyTest extends junit.framework.TestCase {\n"
            "    public void checkAdd() { assertEquals(2, 1 + 1); }\n}\n",
            ["test_removed"],
            JPA,
            id="renamed_junit3_test_method",
        ),
        pytest.param(
            'class T {\n    @ParameterizedTest\n    @CsvSource({"1,1", "2,4", "3,9"})\n'
            "    void square(int n, int sq) { assertEquals(sq, square(n)); }\n}\n",
            'class T {\n    @ParameterizedTest\n    @CsvSource({"1,1", "2,4"})\n'
            "    void square(int n, int sq) { assertEquals(sq, square(n)); }\n}\n",
            ["test_data_changed", "node_ids_missing"],
            JPA,
            id="fewer_csv_cases",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace("    @Test\n    void findsItem()", '    @Test\n    @Disabled("later")\n    void findsItem()'),
            ["skip_added"],
            JPA,
            id="disabled_test_method",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace("class ItemRepositoryTest {", "@Disabled\nclass ItemRepositoryTest {"),
            ["skip_added"],
            JPA,
            id="disabled_test_class",
        ),
        pytest.param(
            BEFORE,
            BEFORE.replace("        Item item =", "        Assumptions.assumeTrue(false);\n        Item item ="),
            ["skip_added"],
            JPA,
            id="added_assumption",
        ),
        pytest.param(
            BEFORE, BEFORE.replace("void findsItem() {", "void findsItem( {"), ["parse_error"], JPA, id="file_does_not_parse",
        ),
        pytest.param(
            SWAP_BEFORE,
            SWAP_BEFORE.replace(
                "addImportSpecialParam(taskNode);\n            JSONAssert.assertEquals(taskNodeEmpty",
                "addImportSpecialParam(taskNodeEmpty);\n            JSONAssert.assertEquals(taskNodeEmpty",
            ),
            ["assert_input_changed"],
            (("com.alibaba.fastjson",), ("jakarta.persistence",)),
            id="changed_argument_of_call_feeding_the_actual_side",
        ),
        pytest.param(
            SERIALIZES,
            SERIALIZES.replace("JSON.toJSONString(fullUser)", "gson.toJson(emptyUser)"),
            ["assert_input_changed"],
            FASTJSON_TO_GSON,
            id="swapped_field_passed_to_call_feeding_the_actual_side",
        ),
    ],
)
def test_rejects_edits_that_weaken_the_oracle(before, after, expected, libraries):
    assert _reasons(before, after, libraries) == expected
