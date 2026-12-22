@smoke
Feature: Session navigation
  Background:
    Given I am logged in as admin

  Scenario: Main pages use EZUI titles without console errors
    When I visit "/", "/network", "/firewall", "/adblock", "/parental", and "/settings"
    Then each browser title should contain "EZUI"
    And there should be no uncaught browser-console error

  Scenario: Desktop navigation lists every primary destination
    When I open the dashboard
    Then it should contain Dashboard, Networks, Firewall, Ad blocking, Parental controls, Settings, Expert mode, and Logout
    And the current page should be highlighted
    And Logout should be the rightmost desktop item

  Scenario: Expert mode opens the backup UI
    When I follow Expert mode
    Then a new tab should target LuCI on the same host at port 8080

  Scenario: Language picker switches to Russian and persists
    When I open the dashboard
    And I select Russian in the language picker
    Then the page should be in Russian
    When I reload the dashboard
    Then the page should still be in Russian
    When I open the network page
    Then the network page should be in Russian
    When I open the firewall page
    Then the firewall page should be in Russian
    When I open the adblock page
    Then the adblock page should be in Russian
    When I open the parental page
    Then the parental page should be in Russian
    When I open the quick controls page
    Then the quick controls page should be in Russian
    When I open the settings page
    Then the settings page should be in Russian
    When I open the dashboard
    Then the page should be in Russian
    When I select English in the language picker
    Then the page should be in English
