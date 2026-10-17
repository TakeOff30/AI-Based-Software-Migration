"""A Java target library's public surface, read from `javap -public` output of its jar."""

from tools.java_surface import common_package, surface_from_javap

JAVAP = """Compiled from "JsonMappingException.java"
public class com.fasterxml.jackson.databind.JsonMappingException extends com.fasterxml.jackson.core.JsonProcessingException {
  public com.fasterxml.jackson.databind.JsonMappingException(java.lang.String);
  public static com.fasterxml.jackson.databind.JsonMappingException from(com.fasterxml.jackson.core.JsonParser, java.lang.String);
  public java.lang.String getMessage();
}
Compiled from "ObjectMapper.java"
public class com.fasterxml.jackson.databind.ObjectMapper extends com.fasterxml.jackson.core.ObjectCodec implements java.io.Serializable {
  protected final com.fasterxml.jackson.databind.cfg.BaseSettings _base;
  public com.fasterxml.jackson.databind.ObjectMapper();
  public <T> T readValue(java.lang.String, java.lang.Class<T>) throws java.io.IOException, com.fasterxml.jackson.core.JsonParseException;
  public <T> T readValue(java.lang.String, com.fasterxml.jackson.core.type.TypeReference) throws java.io.IOException;
  public com.fasterxml.jackson.databind.node.ObjectNode createObjectNode();
}
Compiled from "ArrayNode.java"
public class com.fasterxml.jackson.databind.node.ArrayNode extends com.fasterxml.jackson.databind.node.ContainerNode<com.fasterxml.jackson.databind.node.ArrayNode> {
  public com.fasterxml.jackson.databind.node.ArrayNode add(com.fasterxml.jackson.databind.JsonNode);
  public static final int MAX = 10;
}
Compiled from "SerializationFeature.java"
public final class com.fasterxml.jackson.databind.SerializationFeature extends java.lang.Enum<com.fasterxml.jackson.databind.SerializationFeature> implements com.fasterxml.jackson.databind.cfg.ConfigFeature {
  public static final com.fasterxml.jackson.databind.SerializationFeature INDENT_OUTPUT;
}
"""


def test_classes_methods_fields_and_exceptions_get_their_kinds_and_short_signatures():
    surface = surface_from_javap("com.fasterxml.jackson.core:jackson-databind", "2.9.8", JAVAP)

    kinds = surface.kinds
    assert surface.import_roots == ["com.fasterxml.jackson.databind"]
    assert kinds["com.fasterxml.jackson.databind"] == "module" and kinds["com.fasterxml.jackson.databind.node"] == "module"
    assert kinds["com.fasterxml.jackson.databind.JsonMappingException"] == "exception"
    assert kinds["com.fasterxml.jackson.databind.ObjectMapper"] == "class"
    assert kinds["com.fasterxml.jackson.databind.ObjectMapper.readValue"] == "function"
    assert kinds["com.fasterxml.jackson.databind.SerializationFeature.INDENT_OUTPUT"] == "attribute"
    assert "com.fasterxml.jackson.databind.ObjectMapper._base" not in kinds
    assert surface.signatures["com.fasterxml.jackson.databind.ObjectMapper"] == "()"
    assert surface.signatures["com.fasterxml.jackson.databind.ObjectMapper.readValue"] == (
        "(String, Class<T>) -> T | (String, com.fasterxml.jackson.core.type.TypeReference) -> T")
    assert surface.signatures["com.fasterxml.jackson.databind.JsonMappingException.from"] == (
        "(com.fasterxml.jackson.core.JsonParser, String) -> JsonMappingException  [static]")


def test_the_listing_shows_the_root_package_first_with_its_classes_and_methods():
    listing = surface_from_javap("com.fasterxml.jackson.core:jackson-databind", "2.9.8", JAVAP).prompt_listing(4000)

    lines = listing.splitlines()
    assert lines[0] == "com.fasterxml.jackson.core:jackson-databind 2.9.8: import com.fasterxml.jackson.databind"
    assert "exceptions: com.fasterxml.jackson.databind.JsonMappingException" in lines
    assert "  class ObjectMapper()" in lines and any(line.startswith("    .readValue(String, Class<T>)") for line in lines)
    assert lines.index("com.fasterxml.jackson.databind") < lines.index("com.fasterxml.jackson.databind.node")


def test_the_common_package_is_the_longest_shared_prefix():
    assert common_package(["a.b.c.X", "a.b.c.d.Y", "a.b.Z"]) == "a.b"
    assert common_package(["a.b.X"]) == "a.b"


def test_the_classes_with_the_most_public_methods_are_listed_first_in_their_package():
    javap = JAVAP + """Compiled from "AbstractTypeResolver.java"
public abstract class com.fasterxml.jackson.databind.AbstractTypeResolver {
  public java.lang.String name();
}
"""
    listing = surface_from_javap("com.fasterxml.jackson.core:jackson-databind", "2.9.8", javap).prompt_listing(4000)

    classes = [line for line in listing.splitlines() if line.startswith("  class ")]
    assert classes.index("  class ObjectMapper()") < classes.index("  class AbstractTypeResolver")
