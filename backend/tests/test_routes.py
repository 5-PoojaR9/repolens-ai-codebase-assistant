"""list_routes: web routes found per framework, with the class-level URL prefix applied."""
from app.services import repo_store as rs
from app.services.routes import find_routes, routes_for_agent

SPRING = '''package x;

@Controller
@RequestMapping("/admin")
public class AdminController {
    @GetMapping("/items")
    public String showItems(Model model) {
        return "items";
    }

    @PostMapping("/payment/{id}")
    public String pay(@PathVariable int id) { return "ok"; }

    @RequestMapping(value = "/old", method = RequestMethod.PUT)
    public String old() { return "x"; }
}
'''
SPRING_NO_PREFIX = '''@Controller
public class CustomerViewController {
    @GetMapping("/view_details")
    public String viewDetailsPage() { return "v"; }
}
'''
FLASK = '''from flask import Flask
app = Flask(__name__)

@app.route("/login", methods=["GET", "POST"])
def login():
    pass

@router.get("/users/{id}")
async def get_user(id: int):
    pass
'''
EXPRESS = '''const router = express.Router();
router.post('/orders', createOrder);
app.use('/api', router);
'''


def test_routes_are_found_for_each_framework(tmp_path):
    store = rs.RepoStore(tmp_path)
    repo_id = store.create("r", "zip", "r.zip")["id"]
    src = store.source_dir(repo_id)
    for rel, text in {"src/AdminController.java": SPRING, "src/CustomerViewController.java": SPRING_NO_PREFIX,
                      "app.py": FLASK, "web/routes.js": EXPRESS,
                      "tests/test_x.py": '@app.get("/ignored")\ndef t(): pass\n'}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")

    got = {(r.method, r.path, r.file, r.handler) for r in find_routes(store, repo_id)}
    assert got == {
        ("GET", "/admin/items", "src/AdminController.java", "showItems"),
        ("POST", "/admin/payment/{id}", "src/AdminController.java", "pay"),
        ("PUT", "/admin/old", "src/AdminController.java", "old"),
        ("GET", "/view_details", "src/CustomerViewController.java", "viewDetailsPage"),
        ("GET", "/login", "app.py", "login"),
        ("POST", "/login", "app.py", "login"),
        ("GET", "/users/{id}", "app.py", "get_user"),
        ("POST", "/orders", "web/routes.js", "createOrder"),
        ("MOUNT", "/api", "web/routes.js", "router"),
    }
    text = routes_for_agent(find_routes(store, repo_id), "/admin/**")
    assert text.startswith("3 routes:") and "showItems()" in text and "/login" not in text
    assert "No routes found matching '/nothing'" in routes_for_agent([], "/nothing")


SECURITY = '''@Configuration
public class SecurityConfig {
    SecurityFilterChain chain(HttpSecurity http) throws Exception {
        http.authorizeHttpRequests(auth -> auth
            .requestMatchers("/", "/login",
                    "/css/**").permitAll()
            .requestMatchers("/admin/**", "/customer/**").hasRole("ADMIN")
            .requestMatchers("/advisor/*").hasAnyRole("ADVISOR", "ADMIN")
            .anyRequest().authenticated());
        return http.build();
    }
}
'''


def test_access_overview_labels_each_route_with_who_may_open_it(tmp_path):
    from app.services.routes import access_overview, spring_access_rules, who_can_open

    store = rs.RepoStore(tmp_path)
    repo_id = store.create("r", "zip", "r.zip")["id"]
    src = store.source_dir(repo_id)
    files = {"src/main/java/acme/config/SecurityConfig.java": SECURITY,
             "src/main/java/acme/web/CustomerViewController.java": SPRING_NO_PREFIX.replace(
                 '"/view_details"', '"/customer/add"')}
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")

    rules = spring_access_rules(store, repo_id)
    assert who_can_open("/login", rules) == "PUBLIC"
    assert who_can_open("/css/site/app.css", rules) == "PUBLIC"
    assert who_can_open("/customer/add", rules) == "ADMIN"
    assert who_can_open("/admin", rules) == "ADMIN"
    assert who_can_open("/advisor/home", rules) == "ADVISOR, ADMIN"
    assert who_can_open("/advisor/a/b", rules) == "ANY LOGGED-IN USER"   # '*' is one segment

    text = access_overview(store, repo_id)
    assert "relative to `src/main/java/acme/`" in text
    assert "Role names found in the code: ADMIN, ADVISOR." in text

    from app.services.routes import role_note
    assert role_note(store, repo_id).startswith("Fact from the code: the login roles are ADMIN, ADVISOR;")
    assert "web/CustomerViewController.java:" in text
    assert "GET /customer/add viewDetailsPage():3 [ADMIN]" in text
